# -*- coding: utf-8 -*-
"""Licensed, permission-aware management summaries for the business Bale bot.

This service deliberately uses the business notification bot configured in
Bale settings. It never uses the fixed Almas support or OTP bot credentials.
Only recipient IDs and schedule preferences are persisted in its JSON settings;
bot tokens remain in the existing messaging store.
"""
import json
import os
import threading
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

from rasme_kasebi_persian.core.jalali import gregorian_to_jalali, jalali_to_gregorian
from rasme_shared_core.financial_setup import CURRENCY_TITLES
from rasme_shared_core.licensing import ModuleAccessError
from rasme_shared_core.persian_text import to_persian_digits


SCHEMA_VERSION = 1
REPORT_CATEGORY = "bale_management_report"
ALLOWED_FREQUENCIES = ("daily", "weekly", "monthly")
PERIOD_CHOICES = ("امروز", "۷ روز اخیر", "ماه جاری", "ماه قبل")


def _minor(row, *keys):
    for key in keys:
        try:
            value = row.get(key)
            if value not in (None, ""):
                return int(value)
        except (TypeError, ValueError, OverflowError):
            continue
    return 0


def _row_date(row):
    for key in ("gregorian_date", "invoice_gregorian_date", "transaction_date", "date"):
        value = row.get(key)
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        if value:
            try:
                return date.fromisoformat(str(value)[:10])
            except (TypeError, ValueError):
                pass
    return None


def _is_confirmed(row):
    status = str(row.get("status") or "").strip().casefold()
    deleted = row.get("is_deleted", 0)
    try:
        deleted = bool(int(deleted or 0))
    except (TypeError, ValueError, OverflowError):
        deleted = str(deleted).strip().casefold() in ("true", "yes", "بله")
    return (status in ("تأییدشده", "ثبت‌شده", "قطعی", "posted", "confirmed", "active")
            and not deleted
            and not str(row.get("cancelled_at") or "").strip()
            and not str(row.get("deleted_at") or "").strip())


def _in_period(row, start_date, end_date):
    value = _row_date(row)
    if value is None:
        return False
    try:
        start = start_date if isinstance(start_date, date) else date.fromisoformat(str(start_date)[:10])
        end = end_date if isinstance(end_date, date) else date.fromisoformat(str(end_date)[:10])
    except (TypeError, ValueError):
        return False
    return start <= value <= end


def _period_for_choice(choice, today=None):
    today = today or date.today()
    if choice == "امروز":
        start = end = today
        label = "امروز"
    elif choice == "۷ روز اخیر":
        start, end = today - timedelta(days=6), today
        label = "۷ روز اخیر"
    elif choice == "ماه جاری":
        jy, jm, _ = gregorian_to_jalali(today)
        start = jalali_to_gregorian(jy, jm, 1)
        end = today
        label = "ماه جاری"
    elif choice == "ماه قبل":
        jy, jm, _ = gregorian_to_jalali(today)
        if jm == 1:
            py, pm = jy - 1, 12
        else:
            py, pm = jy, jm - 1
        start = jalali_to_gregorian(py, pm, 1)
        if pm == 12:
            next_month = jalali_to_gregorian(py + 1, 1, 1)
        else:
            next_month = jalali_to_gregorian(py, pm + 1, 1)
        end = next_month - timedelta(days=1)
        label = "ماه قبل"
    else:
        raise ValueError("بازهٔ گزارش معتبر نیست.")
    return start.isoformat(), end.isoformat(), label


def _previous_period_for_frequency(frequency, today):
    """Return the completed period for a scheduled delivery, never a partial day."""
    if frequency == "daily":
        target = today - timedelta(days=1)
        return target.isoformat(), target.isoformat(), "گزارش روزانه"
    if frequency == "weekly":
        end = today - timedelta(days=1)
        start = end - timedelta(days=6)
        return start.isoformat(), end.isoformat(), "گزارش هفتگی"
    jy, jm, _ = gregorian_to_jalali(today)
    if jm == 1:
        py, pm = jy - 1, 12
    else:
        py, pm = jy, jm - 1
    start = jalali_to_gregorian(py, pm, 1)
    next_month = jalali_to_gregorian(py + 1, 1, 1) if pm == 12 else jalali_to_gregorian(py, pm + 1, 1)
    end = next_month - timedelta(days=1)
    return start.isoformat(), end.isoformat(), "گزارش ماهانه"


def _jalali_date_label(value):
    try:
        parsed = date.fromisoformat(str(value)[:10])
        jy, jm, jd = gregorian_to_jalali(parsed)
        return to_persian_digits("{:04d}/{:02d}/{:02d}".format(jy, jm, jd))
    except (TypeError, ValueError):
        return to_persian_digits(str(value or ""))


def _jalali_datetime_label(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        # Schedule timestamps are persisted with the PC's local UTC offset;
        # preserve the recorded wall-clock time when displaying it again.
        return "{}، ساعت {}".format(
            _jalali_date_label(parsed.date().isoformat()),
            to_persian_digits(parsed.strftime("%H:%M")),
        )
    except (TypeError, ValueError):
        return to_persian_digits(str(value or ""))


def _money(amount_minor, currency_code="IRT"):
    code = str(currency_code or "IRT").upper()
    currency = CURRENCY_TITLES.get(code, code)
    try:
        amount = int(amount_minor or 0)
    except (TypeError, ValueError, OverflowError):
        amount = 0
    return "{} {}".format(to_persian_digits("{:,.0f}".format(amount)), currency)


class BaleManagementReportsService(object):
    """Build privacy-filtered management summaries and queue them to Bale.

    ``module_access_policy`` is checked at every public operation. The addon
    requires both the ordinary ``bale`` entitlement and the separately signed
    ``bale_management_reports`` entitlement. RBAC is checked independently.
    """

    def __init__(self, messaging_service, module_access_policy, data_directory,
                 sales_service=None, purchase_service=None, inventory_service=None,
                 consignment_service=None, accounting_service=None,
                 audit_trail_service=None, party_service=None):
        self.messaging = messaging_service
        self.access_policy = module_access_policy
        self.sales = sales_service
        self.purchases = purchase_service
        self.inventory = inventory_service
        self.consignments = consignment_service
        self.accounting = accounting_service
        self.audit_trail = audit_trail_service
        self.parties = party_service
        self.data_directory = Path(data_directory)
        self.settings_path = self.data_directory / "bale_management_reports.json"
        self._lock = threading.RLock()
        self._schedule_lock = threading.Lock()

    def _require_license(self, action="view"):
        if self.access_policy is None:
            raise ModuleAccessError("مجوز گزارش مدیریتی بله فعال نیست.")
        self.access_policy.require_modules(("bale", "bale_management_reports"), action)

    @staticmethod
    def _require_permission(permissions, code, message=None):
        if code not in set(permissions or ()):
            raise PermissionError(message or "دسترسی لازم برای این عملیات در حساب کاربری شما فعال نیست.")

    def can_view(self):
        try:
            self._require_license("view")
            return True
        except Exception:
            return False

    def list_recipients(self, permissions=()):
        self._require_license("view")
        self._require_permission(
            permissions, "settings.manage",
            "مشاهده و انتخاب گیرندگان گزارش مدیریتی فقط برای مدیر مجاز است.",
        )
        if self.messaging is None:
            return []
        # Expose only the active allow-list fields needed by the screen. The
        # bot token and other messaging settings never enter this report UI.
        rows = self.messaging.list_recipients(active_only=True) or ()
        return [{
            "id": str(row.get("id") or ""),
            "display_name": str(row.get("display_name") or "گیرنده"),
            "chat_id": str(row.get("chat_id") or ""),
        } for row in rows if row.get("id") and row.get("chat_id")]

    def _build_sales_section(self, start_date, end_date):
        if self.sales is None:
            return None
        rows = self.sales.list_invoices(status="همه", limit=None) or []
        selected = [row for row in rows if _in_period(row, start_date, end_date) and _is_confirmed(row)]
        totals = defaultdict(int)
        for row in selected:
            totals[str(row.get("currency_code") or "IRT").upper()] += _minor(row, "final_amount_minor")
        returns = self.sales.list_returns() or []
        returned = [row for row in returns if _in_period(row, start_date, end_date)
                    and _is_confirmed(row)]
        deliveries = self.sales.list_delivery_notes() or []
        delivered = [row for row in deliveries if _in_period(row, start_date, end_date)]
        return {"key": "sales", "title": "فروش و تحویل", "metrics": [
            {"label": "فاکتورهای قطعی فروش", "value": to_persian_digits(len(selected))},
            {"label": "برگشت‌های قطعی ثبت‌شده", "value": to_persian_digits(len(returned))},
            {"label": "حواله‌های تحویل ثبت‌شده", "value": to_persian_digits(len(delivered))},
            {"label": "جمع ناخالص فاکتورهای فروش به تفکیک ارز", "value": "، ".join(
                _money(value, code) for code, value in sorted(totals.items())) or "بدون ثبت"},
        ]}

    def _build_purchase_section(self, start_date, end_date):
        if self.purchases is None:
            return None
        rows = self.purchases.list_invoices(status="همه", limit=None) or []
        selected = [row for row in rows if _in_period(row, start_date, end_date) and _is_confirmed(row)]
        totals = defaultdict(int)
        for row in selected:
            totals[str(row.get("currency_code") or "IRT").upper()] += _minor(row, "final_amount_minor")
        returns = self.purchases.list_returns() or []
        returned = [row for row in returns if _in_period(row, start_date, end_date)
                    and _is_confirmed(row)]
        return {"key": "purchases", "title": "خرید", "metrics": [
            {"label": "فاکتورهای قطعی خرید", "value": to_persian_digits(len(selected))},
            {"label": "برگشت‌های ثبت‌شده به فروشنده", "value": to_persian_digits(len(returned))},
            {"label": "جمع ناخالص فاکتورهای خرید به تفکیک ارز", "value": "، ".join(
                _money(value, code) for code, value in sorted(totals.items())) or "بدون ثبت"},
        ]}

    def _build_consignment_section(self, start_date, end_date):
        if self.consignments is None:
            return None
        rows = self.consignments.list(status="همه") or []
        selected = [row for row in rows if _in_period(row, start_date, end_date)]
        counts = defaultdict(int)
        for row in selected:
            counts[str(row.get("status") or "نامشخص")] += 1
        return {"key": "consignments", "title": "محموله‌های امانی", "metrics": [
            {"label": "کل رسیدهای ثبت‌شده", "value": to_persian_digits(len(selected))},
            {"label": "تأییدشده", "value": to_persian_digits(counts.get("تأییدشده", 0))},
            {"label": "پیش‌نویس", "value": to_persian_digits(counts.get("پیش‌نویس", 0))},
            {"label": "لغوشده", "value": to_persian_digits(counts.get("لغوشده", 0))},
        ]}

    def _build_inventory_section(self):
        if self.inventory is None:
            return None
        rows = self.inventory.summary() or []
        by_state = defaultdict(set)
        state_aliases = {
            "قابل‌برداشت": "قابل برداشت", "available": "قابل برداشت",
            "quarantine": "قرنطینه", "waste": "ضایعات",
        }
        for row in rows:
            try:
                balance = float(row.get("balance") or 0)
            except (TypeError, ValueError):
                balance = 0
            if balance > 0:
                state = str(row.get("stock_state") or "نامشخص").strip()
                state = state_aliases.get(state.casefold(), state)
                product = str(row.get("product_id") or row.get("product_name") or "").strip()
                if product:
                    by_state[state].add(product)
        return {"key": "inventory", "title": "وضعیت فعلی انبار", "metrics": [
            {"label": "تعداد کالاهای دارای موجودی قابل‌برداشت", "value": to_persian_digits(len(by_state.get("قابل برداشت", set())))},
            {"label": "تعداد کالاهای دارای موجودی قرنطینه", "value": to_persian_digits(len(by_state.get("قرنطینه", set())))},
            {"label": "تعداد کالاهای دارای موجودی ضایعات", "value": to_persian_digits(len(by_state.get("ضایعات", set())))},
        ], "note": "این بخش تصویر لحظه‌ای موجودی است و به بازهٔ زمانی گزارش محدود نمی‌شود؛ وضعیت‌ها با هم جمع نمی‌شوند."}

    def _build_party_balance_section(self):
        """Aggregate posted net balances once per active party and currency."""
        if self.parties is None or self.accounting is None:
            return None
        # Include inactive parties too: deactivation must not erase a posted
        # receivable or payable from the management snapshot.
        parties = self.parties.list_parties(status="همه") or []
        party_ids = tuple(dict.fromkeys(
            str(row.get("id") or "").strip() for row in parties if str(row.get("id") or "").strip()
        ))
        if not party_ids:
            return {"key": "party_balances", "title": "مطالبات و بدهی اشخاص", "metrics": [
                {"label": "مطالبات از اشخاص", "value": "بدون مانده"},
                {"label": "بدهی به اشخاص", "value": "بدون مانده"},
            ]}
        grouped = {"receivable": defaultdict(int), "payable": defaultdict(int)}
        party_counts = {"receivable": defaultdict(int), "payable": defaultdict(int)}
        # The accounting ledger supports these two base currencies. The
        # returned net debit is positive when the party owes the business and
        # negative when the business owes the party (same sign convention as
        # the established party-ledger screen).
        currencies = tuple(sorted(CURRENCY_TITLES))
        for currency in currencies:
            balances = self.accounting.get_party_net_debit_balances(party_ids, currency) or {}
            for party_id in party_ids:
                try:
                    amount = int(balances.get(party_id, 0) or 0)
                except (TypeError, ValueError, OverflowError):
                    amount = 0
                if amount > 0:
                    grouped["receivable"][currency] += amount
                    party_counts["receivable"][currency] += 1
                elif amount < 0:
                    grouped["payable"][currency] += abs(amount)
                    party_counts["payable"][currency] += 1
        receivables = "، ".join(_money(value, code) for code, value in sorted(grouped["receivable"].items()) if value)
        payables = "، ".join(_money(value, code) for code, value in sorted(grouped["payable"].items()) if value)
        receivable_count = sum(party_counts["receivable"].values())
        payable_count = sum(party_counts["payable"].values())
        return {"key": "party_balances", "title": "مطالبات و بدهی اشخاص", "metrics": [
            {"label": "اشخاص بدهکار به بنگاه", "value": to_persian_digits(receivable_count)},
            {"label": "جمع مطالبات خالص به تفکیک ارز", "value": receivables or "بدون مانده"},
            {"label": "اشخاص بستانکار از بنگاه", "value": to_persian_digits(payable_count)},
            {"label": "جمع بدهی خالص به تفکیک ارز", "value": payables or "بدون مانده"},
        ], "note": "مانده‌ها از روی اسناد قطعی دفترکل و به تفکیک ریال و تومان محاسبه شده‌اند؛ هر شخص حتی با چند نقش فقط یک بار شمرده می‌شود. این بخش ماندهٔ فعلی است و به بازهٔ گزارش محدود نیست."}

    def _build_finance_section(self, start_date, end_date):
        if self.accounting is None:
            return None
        grouped = {"receipt": defaultdict(int), "payment": defaultdict(int)}
        counts = {"receipt": 0, "payment": 0}
        for kind in ("receipt", "payment"):
            rows = self.accounting.list_cash_transactions(
                transaction_type=kind, start_date=start_date, end_date=end_date, limit=None,
            ) or []
            for row in rows:
                status = str(row.get("status") or "").strip().casefold()
                if status not in ("posted", "ثبت‌شده", "قطعی", "تأییدشده"):
                    continue
                currency = str(row.get("currency_code") or "IRT").upper()
                grouped[kind][currency] += _minor(row, "amount_minor", "final_amount_minor")
                counts[kind] += 1
        return {"key": "finance", "title": "دریافت و پرداخت قطعی", "metrics": [
            {"label": "تعداد دریافت‌های قطعی", "value": to_persian_digits(counts["receipt"])},
            {"label": "مبالغ دریافتی به تفکیک ارز", "value": "، ".join(
                _money(value, code) for code, value in sorted(grouped["receipt"].items())) or "بدون ثبت"},
            {"label": "تعداد پرداخت‌های قطعی", "value": to_persian_digits(counts["payment"])},
            {"label": "مبالغ پرداختی به تفکیک ارز", "value": "، ".join(
                _money(value, code) for code, value in sorted(grouped["payment"].items())) or "بدون ثبت"},
        ]}

    def _build_commission_section(self, start_date, end_date):
        if self.sales is None:
            return None
        # Commission/owner-payable figures are a separately licensed business
        # capability, not implied by sales plus accounting visibility.
        self.access_policy.require_modules(("commission",), "view")
        broker_rows = self.sales.get_broker_commission_ledger(
            start_date=start_date, end_date=end_date,
        ) or []
        broker_grouped = defaultdict(lambda: {
            "accrued": 0, "reversed": 0, "earned": 0, "paid": 0,
        })
        for row in broker_rows:
            currency = str(row.get("currency_code") or "IRT").upper()
            broker_grouped[currency]["accrued"] += _minor(row, "commission_amount_minor")
            broker_grouped[currency]["reversed"] += _minor(row, "reversed_minor")
            broker_grouped[currency]["earned"] += _minor(row, "earned_minor")
            broker_grouped[currency]["paid"] += _minor(row, "paid_minor")

        # Owner commission is a separate immutable ledger from broker fees.
        # Its service projection already subtracts sale returns and approved
        # commission revisions; filter by the original invoice date here.
        owner_rows = self.sales.list_owner_commission_entries() or []
        owner_grouped = defaultdict(lambda: {
            "allocated_sales": 0, "owner_payable": 0, "shop_commission": 0,
        })
        owner_selected = [row for row in owner_rows
                          if _in_period(row, start_date, end_date)]
        for row in owner_selected:
            currency = str(row.get("currency") or row.get("currency_code") or "IRT").upper()
            owner_grouped[currency]["allocated_sales"] += _minor(
                row, "net_allocated_net_sale_minor", "allocated_net_sale_minor",
            )
            owner_grouped[currency]["owner_payable"] += _minor(
                row, "net_owner_payable_minor", "owner_payable_minor",
            )
            owner_grouped[currency]["shop_commission"] += _minor(
                row, "net_commission_amount_minor", "commission_amount_minor",
            )

        lines = []
        for code in sorted(set(broker_grouped) | set(owner_grouped)):
            owner_values = owner_grouped.get(code, {})
            broker_values = broker_grouped.get(code, {})
            if owner_values:
                lines.append(
                    "حق‌العمل صاحبان بار — {}: فروش تخصیص‌یافته {}؛ طلب خالص صاحبان بار {}؛ "
                    "درآمد حق‌العمل {}".format(
                        CURRENCY_TITLES.get(code, code),
                        _money(owner_values.get("allocated_sales", 0), code),
                        _money(owner_values.get("owner_payable", 0), code),
                        _money(owner_values.get("shop_commission", 0), code),
                    )
                )
            if broker_values:
                lines.append(
                    "پورسانت واسطه‌گر — {}: ایجادشده {}؛ برگشت‌شده {}؛ مستحق {}؛ پرداخت‌شده {}".format(
                        CURRENCY_TITLES.get(code, code),
                        _money(broker_values.get("accrued", 0), code),
                        _money(broker_values.get("reversed", 0), code),
                        _money(broker_values.get("earned", 0), code),
                        _money(broker_values.get("paid", 0), code),
                    )
                )
        return {"key": "commission", "title": "حق‌العمل صاحبان بار و پورسانت واسطه‌گر", "metrics": [
            {"label": "ردیف‌های حق‌العمل صاحبان بار", "value": to_persian_digits(len(owner_selected))},
            {"label": "ردیف‌های پورسانت واسطه‌گر", "value": to_persian_digits(len(broker_rows))},
            {"label": "خلاصه مبالغ به تفکیک ارز", "value": "\n".join(lines) or "بدون ثبت"},
        ], "note": "مبالغ حق‌العمل صاحب بار پس از اعمال برگشت‌ها و اصلاحات ثبت‌شده محاسبه می‌شوند؛ تسویهٔ نقدی فقط از دفتر مالی قطعی قابل تأیید است."}

    def _build_staff_section(self, start_date, end_date):
        if self.audit_trail is None:
            return None
        start, end = date.fromisoformat(start_date), date.fromisoformat(end_date)
        rows = self.audit_trail.list_events(limit=None) or []
        counts = defaultdict(int)
        for row in rows:
            raw = str(row.get("occurred_at") or "")[:10]
            try:
                event_date = date.fromisoformat(raw)
            except ValueError:
                continue
            if start <= event_date <= end:
                actor = str(row.get("actor_name") or "کاربر نامشخص").strip()
                counts[actor] += 1
        top = sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:10]
        detail = "\n".join("{}: {} رویداد".format(name, to_persian_digits(count)) for name, count in top)
        return {"key": "staff", "title": "فعالیت ثبت‌شدهٔ کارکنان", "metrics": [
            {"label": "تعداد رویدادهای ممیزی‌شده", "value": to_persian_digits(sum(counts.values()))},
            {"label": "تعداد کارکنان دارای فعالیت ثبت‌شده", "value": to_persian_digits(len(counts))},
            {"label": "بیشترین فعالیت‌ها", "value": detail or "بدون ثبت"},
        ], "note": "این آمار تعداد عملیات ثبت‌شده در ردپای ممیزی است؛ معیار سنجش کیفیت یا تکمیل وظایف نیست."}

    def build_report(self, start_date, end_date, period_label, permissions=()):
        self._require_license("view")
        self._require_permission(permissions, "reports.view")
        start = date.fromisoformat(str(start_date))
        end = date.fromisoformat(str(end_date))
        if start > end:
            raise ValueError("تاریخ شروع گزارش نباید بعد از تاریخ پایان باشد.")
        permissions = set(permissions or ())
        sections = []
        section_specs = (
            ("sales.view", self.sales, self._build_sales_section),
            ("purchases.view", self.purchases, self._build_purchase_section),
            ("consignments.view", self.consignments, self._build_consignment_section),
            ("inventory.view", self.inventory, lambda a, b: self._build_inventory_section()),
        )
        for permission, service, builder in section_specs:
            if permission not in permissions or service is None:
                continue
            try:
                section = builder(start_date, end_date)
                if section:
                    sections.append(section)
            except ModuleAccessError:
                continue
        if {"parties.view", "accounting.view"}.issubset(permissions) and self.parties is not None and self.accounting is not None:
            try:
                section = self._build_party_balance_section()
                if section:
                    sections.append(section)
            except ModuleAccessError:
                pass
        if {"accounting.view", "cashbank.view"}.issubset(permissions) and self.accounting is not None:
            try:
                section = self._build_finance_section(start_date, end_date)
                if section:
                    sections.append(section)
            except ModuleAccessError:
                pass
        if {"sales.view", "accounting.view"}.issubset(permissions) and self.sales is not None:
            try:
                section = self._build_commission_section(start_date, end_date)
                if section:
                    sections.append(section)
            except ModuleAccessError:
                pass
        if {"audit.view", "users.view"}.issubset(permissions) and self.audit_trail is not None:
            sections.append(self._build_staff_section(start_date, end_date))
        now = datetime.now().astimezone()
        return {
            "period": str(period_label or "بازهٔ انتخاب‌شده"),
            "start_date": start_date, "end_date": end_date,
            "start_jalali": _jalali_date_label(start_date),
            "end_jalali": _jalali_date_label(end_date),
            "generated_at": now.isoformat(timespec="minutes"),
            "generated_at_jalali": _jalali_date_label(now.date().isoformat()),
            "sections": sections,
            "text": self.format_report_text({
                "period": str(period_label or "بازهٔ انتخاب‌شده"),
                "start_date": start_date, "end_date": end_date,
                "start_jalali": _jalali_date_label(start_date),
                "end_jalali": _jalali_date_label(end_date),
                "generated_at_jalali": _jalali_date_label(now.date().isoformat()),
                "sections": sections,
            }),
        }

    @staticmethod
    def format_report_text(report):
        lines = [
            "گزارش مدیریتی رسم کاسبی",
            "بازه: {} ({} تا {})".format(
                report.get("period", "گزارش"), report.get("start_jalali", "—"),
                report.get("end_jalali", "—")),
            "تاریخ تهیه: {}".format(report.get("generated_at_jalali", "—")),
            "━━━━━━━━━━━━━━━━━━",
        ]
        for section in report.get("sections", ()):
            lines.append("【{}】".format(section.get("title", "گزارش")))
            for metric in section.get("metrics", ()):
                value = str(metric.get("value", "—"))
                if "\n" in value:
                    lines.append("{}:".format(metric.get("label", "")))
                    lines.extend("  {}".format(line) for line in value.splitlines())
                else:
                    lines.append("{}: {}".format(metric.get("label", ""), value))
            if section.get("note"):
                lines.append("یادداشت: {}".format(section["note"]))
            lines.append("──────────────")
        if not report.get("sections"):
            lines.append("برای این حساب کاربری، بخش قابل‌نمایشی با مجوزهای فعلی پیدا نشد.")
        lines.append("این گزارش فقط اطلاعات مجاز حساب کاربری تهیه‌کننده را شامل می‌شود.")
        text = "\n".join(lines)
        # The business-bot outbox has a 4096-character hard limit. Keep a
        # complete, readable prefix ending at a line boundary instead of
        # letting a large staff or commission section fail at send time.
        maximum = 3900
        if len(text) > maximum:
            marker = "\n\nادامهٔ جزئیات به‌دلیل محدودیت طول پیام در این خلاصه درج نشده است."
            text = text[:maximum - len(marker)].rsplit("\n", 1)[0].rstrip() + marker
        return text

    def send_report(self, report, recipient_ids, permissions=(), actor=""):
        self._require_license("write")
        self._require_permission(permissions, "reports.view")
        self._require_permission(permissions, "settings.manage", "برای ارسال گزارش مدیریتی، دسترسی مدیریت تنظیمات لازم است.")
        if not isinstance(report, dict) or not str(report.get("text") or "").strip():
            raise ValueError("ابتدا پیش‌نمایش یک گزارش معتبر تهیه کنید.")
        ids = tuple(dict.fromkeys(str(item or "").strip() for item in (recipient_ids or ()) if str(item or "").strip()))
        if not ids:
            raise ValueError("حداقل یک گیرندهٔ مدیریتی انتخاب کنید.")
        active = {str(row.get("id")) for row in self.list_recipients(permissions)}
        if set(ids) - active:
            raise ValueError("یکی از گیرندگان انتخاب‌شده فعال نیست یا در فهرست ربات کسب‌وکار وجود ندارد.")
        queued = self.messaging.enqueue(ids, report["text"], category=REPORT_CATEGORY, actor=str(actor or "مدیر"))
        ids_to_process = [str(row.get("id")) for row in (queued or ()) if row.get("id")]
        if ids_to_process:
            self.messaging.process_outbox(limit=len(ids_to_process), item_ids=ids_to_process, sync_updates=False)
        return {"queued_count": len(ids_to_process), "outbox_ids": ids_to_process}

    def _load_settings_unchecked(self):
        default = {
            "schema_version": SCHEMA_VERSION, "enabled": False,
            "frequency": "daily", "send_time": "08:00", "recipient_ids": [],
            "last_sent_key": "", "last_sent_at": "",
        }
        try:
            raw = json.loads(self.settings_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return default
        if not isinstance(raw, dict) or raw.get("schema_version") != SCHEMA_VERSION:
            return default
        default.update(raw)
        if default.get("frequency") not in ALLOWED_FREQUENCIES:
            default["frequency"] = "daily"
        if not isinstance(default.get("recipient_ids"), list):
            default["recipient_ids"] = []
        return default

    def get_settings(self, permissions=()):
        self._require_license("view")
        self._require_permission(permissions, "settings.manage")
        return self._load_settings_unchecked()

    def _persist_settings(self, payload):
        """Atomically persist schedule metadata without ever storing bot credentials."""
        self.data_directory.mkdir(parents=True, exist_ok=True)
        temp_path = self.settings_path.with_suffix(".tmp")
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2)
        with self._lock:
            temp_path.write_text(encoded, encoding="utf-8")
            os.replace(str(temp_path), str(self.settings_path))

    def save_settings(self, settings, permissions=(), actor=""):
        self._require_license("write")
        self._require_permission(permissions, "settings.manage", "تنظیم زمان‌بندی و گیرندگان فقط برای مدیر مجاز است.")
        values = dict(settings or {})
        enabled = bool(values.get("enabled"))
        frequency = str(values.get("frequency") or "daily")
        send_time = str(values.get("send_time") or "08:00")
        if frequency not in ALLOWED_FREQUENCIES:
            raise ValueError("دورهٔ زمان‌بندی گزارش معتبر نیست.")
        try:
            hour_text, minute_text = send_time.split(":", 1)
            hour, minute = int(hour_text), int(minute_text)
        except (ValueError, TypeError):
            raise ValueError("ساعت ارسال باید با قالب ساعت:دقیقه وارد شود.")
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError("ساعت ارسال خارج از محدودهٔ مجاز است.")
        recipient_ids = tuple(dict.fromkeys(str(item or "").strip() for item in (values.get("recipient_ids") or ()) if str(item or "").strip()))
        if enabled and not recipient_ids:
            raise ValueError("برای فعال‌کردن گزارش زمان‌بندی‌شده، گیرنده انتخاب کنید.")
        if recipient_ids:
            active = {str(row.get("id")) for row in self.list_recipients(permissions)}
            if set(recipient_ids) - active:
                raise ValueError("فهرست گیرندگان تغییر کرده است؛ گیرندگان را دوباره انتخاب کنید.")
        previous = self._load_settings_unchecked()
        payload = {
            "schema_version": SCHEMA_VERSION, "enabled": enabled,
            "frequency": frequency, "send_time": "{:02d}:{:02d}".format(hour, minute),
            "recipient_ids": list(recipient_ids),
            "last_sent_key": previous.get("last_sent_key", ""),
            "last_sent_at": previous.get("last_sent_at", ""),
            "updated_by": str(actor or "")[:120],
        }
        self._persist_settings(payload)
        return payload

    def run_due_schedule(self, permissions=(), actor="", now=None):
        """Queue one completed-period report at most once per schedule window.

        This is called by the desktop while it is running. If the application is
        closed at the scheduled time, the report is queued on the next launch,
        provided the same schedule window has not already been queued.
        """
        self._require_license("write")
        self._require_permission(permissions, "reports.view")
        self._require_permission(permissions, "settings.manage")
        current = now or datetime.now().astimezone()
        if current.tzinfo is None:
            current = current.astimezone()
        settings = self._load_settings_unchecked()
        if not settings.get("enabled"):
            return {"sent": False, "reason": "disabled"}
        try:
            hour, minute = (int(part) for part in str(settings.get("send_time") or "08:00").split(":", 1))
        except (TypeError, ValueError):
            return {"sent": False, "reason": "invalid_schedule"}
        if (current.hour, current.minute) < (hour, minute):
            return {"sent": False, "reason": "not_due"}
        today = current.date()
        frequency = settings.get("frequency")
        period_anchor = today
        if frequency == "daily":
            due_key = "daily:{}".format(today.isoformat())
        elif frequency == "weekly":
            # Iranian business weeks start on Saturday (weekday 5). Keep the
            # Saturday anchor for the entire week, so a PC that was closed on
            # Saturday can still queue the report when it next opens.
            days_since_saturday = (today.weekday() - 5) % 7
            period_anchor = today - timedelta(days=days_since_saturday)
            jy, jm, jd = gregorian_to_jalali(period_anchor)
            due_key = "weekly:{:04d}/{:02d}/{:02d}".format(jy, jm, jd)
        elif frequency == "monthly":
            # Once the new Jalali month has begun, allow catch-up on any day
            # after the configured time if the app was closed on day one.
            jy, jm, _jd = gregorian_to_jalali(today)
            due_key = "monthly:{:04d}/{:02d}".format(jy, jm)
        else:
            return {"sent": False, "reason": "invalid_schedule"}
        with self._schedule_lock:
            settings = self._load_settings_unchecked()
            if settings.get("last_sent_key") == due_key:
                return {"sent": False, "reason": "already_queued"}
            start, end, label = _previous_period_for_frequency(frequency, period_anchor)
            report = self.build_report(start, end, label, permissions=permissions)
            queued = self.send_report(
                report, settings.get("recipient_ids") or (), permissions=permissions,
                actor=actor or "زمان‌بندی مدیریتی",
            )
            settings["last_sent_key"] = due_key
            settings["last_sent_at"] = current.isoformat(timespec="seconds")
            self._persist_settings(settings)
            return {"sent": True, "queued_count": queued["queued_count"], "due_key": due_key}
