"""Live dashboard adapter backed by operational and accounting services.

All figures are read from the same confirmed business records used by the
operational screens. Missing permissions or unavailable modules produce no
value; this adapter never inserts demo data.
"""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from rasme_kasebi_persian.core.jalali import (
    format_jalali, gregorian_to_jalali, jalali_to_gregorian, JALALI_MONTHS_FA,
)
from rasme_kasebi_persian.ui.dashboard_data import (
    ConsignmentSummary, DashboardActivity, DashboardActivityField,
    DashboardAlert, DashboardMetric,
    DashboardSnapshot, SalesPoint, StockSegment,
)
from rasme_shared_core.financial_setup import CURRENCY_TITLES, format_decimal_persian
from rasme_shared_core.persian_text import (
    normalize_persian_display, rtl_money_text, to_persian_digits,
    to_standard_decimal_text,
)


def _persian_number(value):
    return to_persian_digits(str(value))


def _inventory_movement_activity_description(product_name, quantity_delta, unit_name,
                                             event_type="", cargo_mark=""):
    """Return the inventory activity sentence in the approved Persian order.

    The signed quantity is kept as plain Persian text. The dashboard renderer
    displays its sign and digits in separate Tk labels because legacy Windows
    Tk does not reliably honor Unicode bidi override controls. Event type and
    cargo mark remain available in the ledger but are not injected into this
    concise dashboard sentence.
    """
    try:
        numeric = Decimal(to_standard_decimal_text(quantity_delta))
        if numeric == 0:
            numeric = Decimal("0")
        amount_text = format(numeric.normalize(), "f")
        amount_text = amount_text.replace(".", "٫")
    except (InvalidOperation, TypeError, ValueError):
        amount_text = str(quantity_delta or "0")
        amount_text = amount_text.replace(".", "٫")
    amount = to_persian_digits(amount_text)
    product = normalize_persian_display(product_name or "کالای ثبت‌شده")
    unit = normalize_persian_display(unit_name or "واحد")
    return "برای کالای {}، مقدار {} {} در انبار ثبت شد".format(
        product, amount, unit,
    )


def _inventory_movement_activity_presentation(product_name, quantity_delta,
                                              unit_name, cargo_mark="", unit_dimension=None):
    """Return a sign-free, field-based presentation for inventory activities.

    Direction is expressed as a Persian word (increase/decrease) and quantity
    is stored as an unsigned Persian value.  Thus the view never has to render
    a minus sign inside a mixed RTL sentence.
    """
    try:
        numeric = Decimal(to_standard_decimal_text(quantity_delta))
    except (InvalidOperation, TypeError, ValueError):
        numeric = Decimal("0")
    if numeric < 0:
        direction = "کاهش"
    elif numeric > 0:
        direction = "افزایش"
    else:
        direction = "بدون تغییر"
    display_amount = abs(numeric)
    if unit_dimension == "وزن":
        # Weight in the activity feed is a display value, not an accounting
        # operand. Limit it to at most three fractional digits to prevent raw
        # binary-float tails such as 1.7999999999999998 from leaking into UI.
        display_amount = display_amount.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
    amount_text = format(display_amount.normalize(), "f")
    amount_text = amount_text.replace(".", "٫")
    amount = to_persian_digits(amount_text)
    unit = normalize_persian_display(unit_name or "واحد")
    product = normalize_persian_display(product_name or "کالای ثبت‌شده")
    fields = [
        DashboardActivityField("کالا", product),
        DashboardActivityField(
            "تغییر", "{} {} {}".format(direction, amount, unit),
            tone="danger" if numeric < 0 else "success" if numeric > 0 else "normal",
        ),
    ]
    cargo = normalize_persian_display(cargo_mark or "").strip()
    if cargo:
        fields.append(DashboardActivityField("علامت بار", cargo))
    return "گردش موجودی ثبت شد", tuple(fields)


def normalize_event_type(value):
    """Normalize event labels without altering their business meaning."""
    return str(value or "رویداد موجودی").strip() or "رویداد موجودی"


def _safe_minor(value):
    try:
        return int(value or 0)
    except (TypeError, ValueError, OverflowError):
        return 0


def _credit_return_activity(party_kind, party_name, amount_text, document_kind, document_no):
    """Put the document type and its number first in the RTL activity feed."""
    return "برگشت {} به شماره «{}» برای {} «{}» ثبت شد؛ اعتبار ثبت‌شده: {}".format(
        document_kind, document_no, party_kind, party_name or "طرف حساب", amount_text,
    )


def _cash_activity(is_receipt, party_name, amount_text):
    """Keep the party/action before the amount in RTL activity sentences."""
    party = party_name or "طرف حساب"
    if is_receipt:
        return "از طرف حساب «{}» مبلغ {} دریافت شد".format(party, amount_text)
    return "به طرف حساب «{}» مبلغ {} پرداخت شد".format(party, amount_text)


def _net_weight(lines):
    total = Decimal("0")
    found = False
    for line in lines:
        value = line.get("net_weight_kg")
        if value in (None, ""):
            continue
        try:
            total += Decimal(str(value))
            found = True
        except (InvalidOperation, ValueError, TypeError):
            continue
    if not found:
        return "—"
    return "{} کیلوگرم".format(_persian_number(format(total.normalize(), "f")))


def _activity_time(value, local_timezone=None):
    """Format a stored UTC/offset timestamp as the computer's local time."""
    if value in (None, ""):
        return ""
    try:
        raw = str(value).strip()
        if raw.endswith(("Z", "z")):
            raw = raw[:-1] + "+00:00"
        parsed = datetime.fromisoformat(raw)
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(local_timezone) if local_timezone is not None else parsed.astimezone()
        return _persian_number(parsed.strftime("%H:%M"))
    except (TypeError, ValueError, OverflowError):
        return ""


def _activity_sort_key(value):
    """Return a comparable, UTC-normalized key for mixed legacy timestamps."""
    if value in (None, ""):
        return ""
    try:
        raw = str(value).strip()
        if raw.endswith(("Z", "z")):
            raw = raw[:-1] + "+00:00"
        parsed = datetime.fromisoformat(raw)
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
        return parsed.isoformat(timespec="microseconds")
    except (TypeError, ValueError, OverflowError):
        return str(value)


def _date_value(value):
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return datetime.strptime(str(value)[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def jalali_month_bounds(today):
    """Return [Gregorian first day, Gregorian next month) for the Jalali month."""
    if isinstance(today, datetime):
        today = today.date()
    if not isinstance(today, date):
        raise TypeError("تاریخ مبنا باید معتبر باشد.")
    jalali_year, jalali_month, _jalali_day = gregorian_to_jalali(today)
    start = jalali_to_gregorian(jalali_year, jalali_month, 1)
    if jalali_month == 12:
        end = jalali_to_gregorian(jalali_year + 1, 1, 1)
    else:
        end = jalali_to_gregorian(jalali_year, jalali_month + 1, 1)
    return start, end, jalali_year, jalali_month


def _commission_entry_invoice_date(entry):
    """Read the source invoice date; never substitute entry-created time."""
    value = _date_value(entry.get("invoice_gregorian_date"))
    if value is not None:
        return value
    raw_jalali = str(entry.get("invoice_jalali_date") or "").strip()
    if not raw_jalali:
        return None
    from rasme_shared_core.persian_text import to_standard_digits
    try:
        parts = to_standard_digits(raw_jalali).replace("-", "/").split("/")
        if len(parts) != 3:
            return None
        year, month, day = (int(part) for part in parts)
        return jalali_to_gregorian(year, month, day)
    except (TypeError, ValueError, OverflowError):
        return None


class ConsignmentDashboardDataSource(object):
    """Build dashboard data from services explicitly authorized by the app."""

    def __init__(self, service, can_view=True, inventory_service=None,
                 can_view_inventory=False, actor_user_id="system",
                 sales_service=None, can_view_sales=False,
                 purchase_service=None, can_view_purchases=False,
                 catalog_service=None, accounting_service=None, accounting_sync_service=None,
                 can_view_finance=False, can_view_commission=False,
                 can_view_cash_transactions=False, financial_setup_service=None,
                 local_today=None):
        self.service = service
        self.can_view = bool(can_view)
        self.inventory_service = inventory_service
        self.can_view_inventory = bool(can_view_inventory)
        self.actor_user_id = str(actor_user_id or "system")
        self.sales_service = sales_service
        self.can_view_sales = bool(can_view_sales)
        self.purchase_service = purchase_service
        self.can_view_purchases = bool(can_view_purchases)
        self.catalog_service = catalog_service
        self._unit_dimension_cache = {}
        self.accounting_service = accounting_service
        self.accounting_sync_service = accounting_sync_service
        self.can_view_finance = bool(can_view_finance)
        self.can_view_commission = bool(can_view_commission)
        self.can_view_cash_transactions = bool(can_view_cash_transactions)
        self.financial_setup_service = financial_setup_service
        self.local_today = local_today

    def _unit_dimension(self, unit_id):
        """Resolve a snapshot unit's dimension for presentation-only formatting."""
        key = str(unit_id or "")
        if not key:
            return ""
        if key not in self._unit_dimension_cache:
            dimension = ""
            try:
                unit = self.catalog_service.get_unit(key) if self.catalog_service else None
                dimension = str((unit or {}).get("dimension") or "")
            except Exception:
                dimension = ""
            self._unit_dimension_cache[key] = dimension
        return self._unit_dimension_cache[key]

    def _today(self):
        return self.local_today or datetime.now().date()

    def _currency(self):
        try:
            settings = self.financial_setup_service.get_settings() if self.financial_setup_service else {}
        except Exception:
            settings = {}
        currency = str((settings or {}).get("base_currency") or "").upper()
        if currency not in CURRENCY_TITLES:
            currency = "IRT"
        return currency, CURRENCY_TITLES[currency]

    def _money_value(self, amount):
        return format_decimal_persian(Decimal(_safe_minor(amount)))

    @staticmethod
    def _same_currency(record, currency):
        """Avoid adding historical records denominated in different currencies."""
        record_currency = str(
            (record or {}).get("base_currency")
            or (record or {}).get("currency_code")
            or (record or {}).get("currency")
            or currency
        ).upper()
        return record_currency == str(currency or "").upper()

    def _money_text(self, amount, currency_title):
        return rtl_money_text(self._money_value(amount), currency_title)

    def _sync_accounting(self):
        if not self.can_view_finance or self.accounting_sync_service is None:
            return True
        sync = getattr(self.accounting_sync_service, "sync_operational_documents", None)
        if not callable(sync):
            return True
        # This import is idempotent (stable source keys). It ensures that
        # confirmed invoices and their returns are reflected in the ledger
        # even when the operator opens the dashboard before the finance page.
        try:
            result = sync(
                sales_service=self.sales_service if self.can_view_sales else None,
                purchase_service=self.purchase_service if self.can_view_purchases else None,
                actor_user_id=self.actor_user_id,
                consignment_service=self.service,
                base_currency=self._currency()[0],
            )
            if isinstance(result, dict) and result.get("failed"):
                return False
            return True
        except Exception:
            # A dashboard must remain available when a legacy ledger needs
            # attention; the financial page exposes the detailed error.
            return False

    def _open_balance_total(self, invoices, document_type, currency):
        if not self.can_view_finance or self.accounting_service is None:
            return None
        total = 0
        bulk_getter = getattr(self.accounting_service, "get_open_document_balances", None)
        if callable(bulk_getter):
            try:
                balances = bulk_getter(
                    document_type, [invoice["id"] for invoice in invoices], currency,
                ) or {}
                return sum(_safe_minor(value) for value in balances.values())
            except Exception:
                return None
        getter = getattr(self.accounting_service, "get_open_document_balance", None)
        if not callable(getter):
            return None
        for invoice in invoices:
            try:
                total += _safe_minor(getter(document_type, invoice["id"], currency))
            except Exception:
                return None
        return total

    def get_dashboard_snapshot(self):
        if self.can_view_inventory and self.inventory_service is not None:
            try:
                if self.can_view and self.service is not None:
                    self.inventory_service.import_confirmed_consignments(
                        self.service.database, self.actor_user_id,
                    )
            except Exception:
                # Inventory remains readable; its own page reports operational errors.
                pass

        records = []
        consignment_overview = None
        if self.can_view and self.service is not None:
            overview_getter = getattr(self.service, "get_dashboard_overview", None)
            if callable(overview_getter):
                try:
                    candidate = overview_getter(recent_limit=3)
                    if isinstance(candidate, dict) and isinstance(candidate.get("recent", []), (list, tuple)):
                        consignment_overview = candidate
                        records = list(candidate.get("recent") or [])
                except Exception:
                    consignment_overview = None
            if consignment_overview is None:
                try:
                    records = self.service.list() or []
                except Exception:
                    records = []

        can_show_anything = any((
            self.can_view, self.can_view_inventory,
            self.can_view_sales, self.can_view_purchases,
            self.can_view_finance, self.can_view_commission,
        ))
        if not can_show_anything:
            return DashboardSnapshot()

        metrics = {}
        alerts = []
        activities_with_sort = []
        summaries = []
        sales_points = ()
        stock_breakdown = ()
        today = self._today()
        today_iso = today.strftime("%Y-%m-%d")
        today_jalali = format_jalali(today)
        currency, currency_title = self._currency()

        # Consignment register
        if self.can_view and self.service is not None:
            if consignment_overview is not None:
                confirmed = int(consignment_overview.get("confirmed_count", 0) or 0)
                drafts = int(consignment_overview.get("draft_count", 0) or 0)
                cancelled = int(consignment_overview.get("cancelled_count", 0) or 0)
                total_consignments = int(consignment_overview.get("total_count", 0) or 0)
                # The repository already supplied child lines for the recent
                # slice; no per-document service.get() round trips are needed.
                detailed = records[:3]
            else:
                confirmed = sum(1 for record in records if record.get("status") == "تأییدشده")
                drafts = sum(1 for record in records if record.get("status") == "پیش‌نویس")
                cancelled = sum(1 for record in records if record.get("status") == "لغوشده")
                total_consignments = len(records)
                detailed = []
                for record in records[:3]:
                    try:
                        item = self.service.get(record["id"])
                    except Exception:
                        item = None
                    if item:
                        detailed.append(item)
            metrics["active_consignments"] = DashboardMetric(
                value=_persian_number(confirmed),
                note="کل: {}  |  پیش‌نویس: {}  |  لغوشده: {}".format(
                    _persian_number(total_consignments), _persian_number(drafts), _persian_number(cancelled),
                ),
                target_page="فهرست محموله‌ها",
                target_filters={"status": "تأییدشده"},
            )
            # Read-only stock lifecycle facts are used only to label rows in the
            # dashboard's recent-consignments table (available / being sold / finished).
            stock_lifecycle = {}
            if self.can_view_inventory and self.inventory_service is not None and detailed:
                try:
                    recent_ids = [str(item.get("id") or "") for item in detailed if item.get("id")]
                    stock_lifecycle = self.inventory_service.get_consignment_stock_summaries(recent_ids) or {}
                except Exception:
                    # Keep the dashboard available if inventory cannot be queried.
                    stock_lifecycle = {}

            for item in detailed:
                lines = item.get("lines") or ()
                product_names = []
                for line in lines:
                    name = str(line.get("product_name_snapshot") or "").strip()
                    if name and name not in product_names:
                        product_names.append(name)
                product = product_names[0] if product_names else "—"
                if len(product_names) > 1:
                    product = "{} و {} قلم دیگر".format(product, _persian_number(len(product_names) - 1))
                display_status = item.get("status", "")
                if display_status in ("تأییدشده", "تاییدشده"):
                    lifecycle = stock_lifecycle.get(str(item.get("id") or ""))
                    if lifecycle is not None:
                        try:
                            remaining = Decimal(str(lifecycle.get("remaining_quantity") or "0"))
                            sale_events = int(lifecycle.get("sale_event_count") or 0)
                        except (InvalidOperation, TypeError, ValueError):
                            remaining, sale_events = None, 0
                        if remaining is not None:
                            if sale_events:
                                display_status = "در حال فروش" if remaining > 0 else "تمام‌شده"
                            else:
                                display_status = "موجود در انبار" if remaining > 0 else "تمام‌شده"
                summaries.append(ConsignmentSummary(
                    date=_persian_number(item.get("jalali_date", "")),
                    status=display_status, net_weight=_net_weight(lines),
                    owner=item.get("owner_name_snapshot", ""), product=product,
                    number=_persian_number(item.get("document_no", "")),
                    consignment_id=item.get("id", ""),
                ))
                status = item.get("status")
                if status == "تأییدشده":
                    tone = "success"
                elif status == "لغوشده":
                    tone = "danger"
                else:
                    tone = "warning"
                display_title = (
                    "محموله تأیید شد" if status == "تأییدشده" else
                    "محموله لغو شد" if status == "لغوشده" else
                    "پیش‌نویس محموله ثبت شد"
                )
                # The compatibility description is deliberately plain Persian.
                # All variable details live in display_fields below.
                description = display_title
                stamp = item.get("updated_at") or item.get("created_at")
                activities_with_sort.append((_activity_sort_key(stamp), DashboardActivity(
                    time_text=_activity_time(stamp), description=description, tone=tone,
                    target_page="فهرست محموله‌ها", target_id=str(item.get("id") or ""),
                    target_filters={"search": str(item.get("document_no") or "")},
                    category="consignment",
                    display_title=display_title,
                    display_fields=(
                        DashboardActivityField("صاحب بار", normalize_persian_display(
                            item.get("owner_name_snapshot", "") or "صاحب بار نامشخص"
                        )),
                        DashboardActivityField(
                            "شماره محموله", str(item.get("document_no") or ""), "ltr",
                        ),
                    ),
                )))
            if drafts:
                alerts.append(DashboardAlert(
                    title="{} محموله پیش‌نویس؛ هنوز تأیید نهایی نشده است".format(_persian_number(drafts)),
                    occurred_at="نیازمند بررسی", severity="warning",
                    target_page="فهرست محموله‌ها", target_status="پیش‌نویس",
                    target_filters={"status": "پیش‌نویس"}, category="consignment_drafts",
                ))

        # Sales, sale returns, sales trend, and commission records
        sales_invoices = []
        sales_drafts = []
        sales_returns = []
        sales_loaded = False
        if self.can_view_sales and self.sales_service is not None:
            try:
                sales_invoices = self.sales_service.list_invoices(status="تأییدشده") or []
                sales_drafts = self.sales_service.list_invoices(status="پیش‌نویس") or []
                sales_returns = self.sales_service.list_returns() or []
                sales_loaded = True
            except Exception:
                sales_invoices, sales_drafts, sales_returns = [], [], []

            if sales_loaded:
                net_by_day = {}
                sales_invoices = [row for row in sales_invoices if self._same_currency(row, currency)]
                sales_returns = [row for row in sales_returns if self._same_currency(row, currency)]
                for invoice in sales_invoices:
                    invoice_date = _date_value(invoice.get("gregorian_date"))
                    if invoice_date is None:
                        continue
                    day_key = invoice_date.strftime("%Y-%m-%d")
                    net_by_day[day_key] = net_by_day.get(day_key, 0) + _safe_minor(invoice.get("final_amount_minor"))
                for returned in sales_returns:
                    return_date = _date_value(returned.get("gregorian_date"))
                    if return_date is None:
                        continue
                    day_key = return_date.strftime("%Y-%m-%d")
                    net_by_day[day_key] = net_by_day.get(day_key, 0) - _safe_minor(returned.get("customer_credit_minor"))

                today_sales = net_by_day.get(today_iso, 0)
                metrics["today_sales"] = DashboardMetric(
                    value=self._money_value(today_sales),
                    note="فروش قطعی امروز پس از برگشت | {}".format(currency_title),
                    target_page="فهرست فروش‌ها",
                    target_filters={"status": "تأییدشده", "search": today_jalali},
                )
                points = []
                for day_offset in range(6, -1, -1):
                    day = today - timedelta(days=day_offset)
                    day_key = day.strftime("%Y-%m-%d")
                    points.append(SalesPoint(
                        label=format_jalali(day), value=float(net_by_day.get(day_key, 0)),
                        target_page="فهرست فروش‌ها",
                        target_filters={"status": "تأییدشده", "search": format_jalali(day)},
                    ))
                sales_points = tuple(points)

                for returned in sales_returns[:3]:
                    stamp = returned.get("created_at") or returned.get("gregorian_date")
                    number = str(returned.get("document_no") or "")
                    description = "برگشت از فروش ثبت شد"
                    activities_with_sort.append((_activity_sort_key(stamp), DashboardActivity(
                        time_text=_activity_time(stamp), description=description, tone="warning",
                        target_page="برگشت از فروش", target_id=str(returned.get("id") or ""),
                        target_filters={"search": number}, category="sales_return",
                        display_title="برگشت از فروش ثبت شد",
                        display_fields=(
                            DashboardActivityField("مشتری", normalize_persian_display(
                                returned.get("customer_name_snapshot", "") or "مشتری نامشخص"
                            )),
                            DashboardActivityField("شماره برگشت", number, "ltr"),
                            DashboardActivityField(
                                "اعتبار ثبت‌شده",
                                self._money_text(returned.get("customer_credit_minor"), currency_title),
                            ),
                        ),
                    )))
                for invoice in sales_invoices[:4]:
                    stamp = invoice.get("updated_at") or invoice.get("created_at") or invoice.get("gregorian_date")
                    number = str(invoice.get("document_no") or "")
                    description = "فاکتور فروش تأیید شد"
                    activities_with_sort.append((_activity_sort_key(stamp), DashboardActivity(
                        time_text=_activity_time(stamp), description=description, tone="success",
                        target_page="فهرست فروش‌ها", target_id=str(invoice.get("id") or ""),
                        target_filters={"status": "تأییدشده", "search": number}, category="sales",
                        display_title="فاکتور فروش تأیید شد",
                        display_fields=(
                            DashboardActivityField("مشتری", normalize_persian_display(
                                invoice.get("customer_name_snapshot", "") or "مشتری نامشخص"
                            )),
                            DashboardActivityField("شماره فاکتور", number, "ltr"),
                        ),
                    )))
                if sales_drafts:
                    alerts.append(DashboardAlert(
                        title="{} پیش‌نویس فروش؛ نیازمند بررسی و قطعی‌سازی".format(_persian_number(len(sales_drafts))),
                        occurred_at="نیازمند بررسی", severity="warning",
                        target_page="فهرست فروش‌ها", target_status="پیش‌نویس",
                        target_filters={"status": "پیش‌نویس"}, category="sales_drafts",
                    ))

        if self.can_view_commission and self.sales_service is not None:
            try:
                entries = self.sales_service.list_owner_commission_entries() or []
                entries = [row for row in entries if self._same_currency(row, currency)]
                owner_total = sum(_safe_minor(row.get("net_owner_payable_minor", row.get("owner_payable_minor")))
                                  for row in entries)
                month_start, month_end, jalali_year, jalali_month = jalali_month_bounds(today)
                monthly_entries = []
                for row in entries:
                    invoice_date = _commission_entry_invoice_date(row)
                    if invoice_date is not None and month_start <= invoice_date < month_end:
                        monthly_entries.append(row)
                commission_total = sum(
                    _safe_minor(row.get("net_commission_amount_minor", row.get("commission_amount_minor")))
                    for row in monthly_entries
                )
                metrics["consignor_payables"] = DashboardMetric(
                    value=self._money_value(owner_total),
                    note="پس از برگشت؛ پرداخت پس از وصول واقعی مشتری",
                    target_page="دفتر حق‌العمل و عملکرد صاحبان بار",
                )
                metrics["commission_income"] = DashboardMetric(
                    value=self._money_value(commission_total),
                    note="حق‌العمل خالص فروش‌های ماه {} {} پس از برگشت | {}".format(
                        JALALI_MONTHS_FA[jalali_month - 1], _persian_number(jalali_year), currency_title,
                    ),
                    target_page="دفتر حق‌العمل و عملکرد صاحبان بار",
                )
            except Exception:
                pass

        # Purchase invoices and returns (activity and draft alerts)
        purchase_invoices = []
        purchase_drafts = []
        purchase_returns = []
        purchases_loaded = False
        if self.can_view_purchases and self.purchase_service is not None:
            try:
                purchase_invoices = self.purchase_service.list_invoices(status="تأییدشده") or []
                purchase_drafts = self.purchase_service.list_invoices(status="پیش‌نویس") or []
                purchases_loaded = True
                try:
                    purchase_returns = self.purchase_service.list_returns() or []
                except Exception:
                    purchase_returns = []
            except Exception:
                purchase_invoices, purchase_drafts = [], []
            purchase_returns = [row for row in purchase_returns if self._same_currency(row, currency)
                                and row.get("status", "تأییدشده") == "تأییدشده"]
            for returned in purchase_returns[:3]:
                stamp = returned.get("created_at") or returned.get("gregorian_date")
                number = str(returned.get("document_no") or "")
                description = "برگشت از خرید ثبت شد"
                activities_with_sort.append((_activity_sort_key(stamp), DashboardActivity(
                    time_text=_activity_time(stamp), description=description, tone="warning",
                    target_page="برگشت از خرید", target_id=str(returned.get("id") or ""),
                    target_filters={"search": number}, category="purchase_return",
                    display_title="برگشت از خرید ثبت شد",
                    display_fields=(
                        DashboardActivityField("تأمین‌کننده", normalize_persian_display(
                            returned.get("supplier_name_snapshot", "") or "تأمین‌کننده نامشخص"
                        )),
                        DashboardActivityField("شماره برگشت", number, "ltr"),
                        DashboardActivityField(
                            "اعتبار ثبت‌شده",
                            self._money_text(returned.get("supplier_credit_minor"), currency_title),
                        ),
                    ),
                )))
            for invoice in purchase_invoices[:3]:
                stamp = invoice.get("updated_at") or invoice.get("created_at") or invoice.get("gregorian_date")
                number = str(invoice.get("document_no") or "")
                description = "فاکتور خرید قطعی شد"
                activities_with_sort.append((_activity_sort_key(stamp), DashboardActivity(
                    time_text=_activity_time(stamp), description=description, tone="accent",
                    target_page="فهرست خریدها", target_id=str(invoice.get("id") or ""),
                    target_filters={"status": "تأییدشده", "search": number}, category="purchase",
                    display_title="فاکتور خرید قطعی شد",
                    display_fields=(
                        DashboardActivityField("تأمین‌کننده", normalize_persian_display(
                            invoice.get("supplier_name_snapshot", "") or "تأمین‌کننده نامشخص"
                        )),
                        DashboardActivityField("شماره فاکتور", number, "ltr"),
                    ),
                )))
            if purchase_drafts:
                alerts.append(DashboardAlert(
                    title="{} پیش‌نویس خرید؛ نیازمند بررسی و قطعی‌سازی".format(_persian_number(len(purchase_drafts))),
                    occurred_at="نیازمند بررسی", severity="warning",
                    target_page="فهرست خریدها", target_status="پیش‌نویس",
                    target_filters={"status": "پیش‌نویس"}, category="purchase_drafts",
                ))

        # Inventory balances are counts of actual ledger rows, not summed
        # quantities: different base units must never be added together.
        if self.can_view_inventory and self.inventory_service is not None:
            try:
                balances = self.inventory_service.list_balances(include_zero=False) or []
                consigned_balances = [row for row in balances if row.get("source_type", "امانی") == "امانی"]
                available = [row for row in consigned_balances
                             if row.get("stock_state") == "قابل برداشت" and Decimal(str(row.get("balance", 0))) > 0]
                quarantined = [row for row in consigned_balances
                               if row.get("stock_state") == "قرنطینه" and Decimal(str(row.get("balance", 0))) > 0]
                metrics["consigned_inventory"] = DashboardMetric(
                    value="{} ردیف".format(_persian_number(len(consigned_balances))),
                    note="قابل برداشت: {} | قرنطینه: {}".format(
                        _persian_number(len(available)), _persian_number(len(quarantined)),
                    ),
                    target_page="موجودی کلی انبار",
                    target_filters={"source_type": "فقط کالای امانی"},
                )

                stock_segments = []
                segment_specs = (
                    ("امانی و قابل برداشت", lambda row: row.get("source_type", "امانی") == "امانی" and row.get("stock_state") == "قابل برداشت",
                     "accent", {"source_type": "فقط کالای امانی", "stock_state": "قابل برداشت"}),
                    ("خرید فروشگاه و قابل برداشت", lambda row: row.get("source_type") == "خرید" and row.get("stock_state") == "قابل برداشت",
                     "blue", {"source_type": "فقط کالای خریداری‌شده فروشگاه", "stock_state": "قابل برداشت"}),
                    ("قرنطینه", lambda row: row.get("stock_state") == "قرنطینه",
                     "warning", {"stock_state": "قرنطینه"}),
                    ("ضایعات", lambda row: row.get("stock_state") == "ضایعات",
                     "danger", {"stock_state": "ضایعات"}),
                )
                for label, predicate, tone, target_filters in segment_specs:
                    count = sum(1 for row in balances if predicate(row) and Decimal(str(row.get("balance", 0))) > 0)
                    if count:
                        stock_segments.append(StockSegment(
                            label=label, value=float(count), display_value="{} ردیف".format(_persian_number(count)),
                            tone=tone, target_page="موجودی کلی انبار", target_filters=target_filters,
                        ))

                stock_breakdown = tuple(stock_segments)
                quarantine_count = sum(
                    1 for row in balances
                    if row.get("stock_state") == "قرنطینه" and Decimal(str(row.get("balance", 0))) > 0
                )
                waste_count = sum(
                    1 for row in balances
                    if row.get("stock_state") == "ضایعات" and Decimal(str(row.get("balance", 0))) > 0
                )
                if quarantine_count:
                    alerts.append(DashboardAlert(
                        title="{} ردیف موجودی قرنطینه؛ نیازمند بررسی".format(_persian_number(quarantine_count)),
                        occurred_at="نیازمند بررسی انبار", severity="warning",
                        target_page="موجودی کلی انبار", target_filters={"stock_state": "قرنطینه"},
                        category="inventory_quarantine",
                    ))
                if waste_count:
                    alerts.append(DashboardAlert(
                        title="{} ردیف موجودی ضایعات؛ نیازمند تعیین تکلیف".format(_persian_number(waste_count)),
                        occurred_at="مشاهده سوابق انبار", severity="danger",
                        target_page="موجودی کلی انبار", target_filters={"stock_state": "ضایعات"},
                        category="inventory_waste",
                    ))

                # Show the full inventory movement stream's newest events.
                cursor = self.inventory_service.database.connection.execute(
                    """SELECT l.event_type,l.quantity_delta,l.stock_state,l.occurred_at,
                              s.id AS source_id,s.source_type,s.product_name,s.owner_name,
                              s.supplier_name,s.base_unit_id,s.base_unit_name,s.cargo_mark,s.consignment_no
                       FROM inventory_ledger l JOIN inventory_sources s ON s.id=l.source_id
                       ORDER BY l.occurred_at DESC,l.id DESC LIMIT 5""")
                rows = cursor.fetchall() if hasattr(cursor, "fetchall") else cursor
                for row in rows:
                    display_title, display_fields = _inventory_movement_activity_presentation(
                        row["product_name"], row["quantity_delta"], row["base_unit_name"],
                        row["cargo_mark"], unit_dimension=self._unit_dimension(row["base_unit_id"]),
                    )
                    description = display_title
                    source_filter = (
                        "فقط کالای خریداری‌شده فروشگاه"
                        if row["source_type"] == "خرید" else "فقط کالای امانی"
                    )
                    activities_with_sort.append((_activity_sort_key(row["occurred_at"]), DashboardActivity(
                        time_text=_activity_time(row["occurred_at"]), description=description,
                        tone="warning" if row["stock_state"] == "قرنطینه" else "accent",
                        target_page="موجودی کلی انبار",
                        target_filters={"source_type": source_filter, "stock_state": row["stock_state"]},
                        category="inventory",
                        display_title=display_title, display_fields=display_fields,
                    )))
            except Exception:
                # Preserve the rest of the dashboard if the inventory ledger
                # cannot currently be read.
                pass
        else:
            stock_breakdown = ()

        # Finance ledger: idempotently sync confirmed operational documents,
        # then show only open invoice balances (unallocated advances excluded).
        if self.can_view_finance and self.accounting_service is not None:
            accounting_sync_ok = self._sync_accounting()
            if accounting_sync_ok and self.can_view_sales and sales_loaded:
                receivables = self._open_balance_total(sales_invoices, "sales_invoice", currency)
                if receivables is not None:
                    metrics["customer_receivables"] = DashboardMetric(
                        value=self._money_value(receivables),
                        note="مانده فاکتورهای قطعی؛ پیش‌دریافت جداست",
                        target_page="فهرست فروش‌ها",
                        target_filters={"status": "تأییدشده"},
                    )
            if accounting_sync_ok and self.can_view_purchases and purchases_loaded:
                eligible_purchase_invoices = [row for row in purchase_invoices if self._same_currency(row, currency)]
                supplier_payables = self._open_balance_total(eligible_purchase_invoices, "purchase_invoice", currency)
                if supplier_payables is not None:
                    metrics["supplier_payables"] = DashboardMetric(
                        value=self._money_value(supplier_payables),
                        note="مانده فاکتورهای خرید قطعی | {}".format(currency_title),
                        target_page="فهرست خریدها", target_filters={"status": "تأییدشده"},
                    )
            try:
                recent_transactions = (
                    self.accounting_service.list_cash_transactions(limit=5) or []
                    if self.can_view_cash_transactions else []
                )
                for transaction in recent_transactions:
                    if transaction.get("status") != "posted":
                        continue
                    is_receipt = transaction.get("transaction_type") == "receipt"
                    transaction_page = "دریافت وجه" if is_receipt else "پرداخت وجه"
                    stamp = transaction.get("created_at") or transaction.get("transaction_date")
                    description = "دریافت وجه ثبت شد" if is_receipt else "پرداخت وجه ثبت شد"
                    activities_with_sort.append((_activity_sort_key(stamp), DashboardActivity(
                        time_text=_activity_time(stamp), description=description,
                        tone="success" if is_receipt else "warning", target_page=transaction_page,
                        target_id=str(transaction.get("id") or ""), category="cash",
                        display_title="دریافت وجه ثبت شد" if is_receipt else "پرداخت وجه ثبت شد",
                        display_fields=(
                            DashboardActivityField("طرف حساب", normalize_persian_display(
                                transaction.get("party_name_snapshot") or "طرف حساب نامشخص"
                            )),
                            DashboardActivityField(
                                "مبلغ دریافت" if is_receipt else "مبلغ پرداخت",
                                self._money_text(transaction.get("amount_minor"), currency_title),
                            ),
                        ),
                    )))
            except Exception:
                pass

        # Merge the operational streams into one truly newest-first timeline.
        activities_with_sort.sort(key=lambda item: item[0], reverse=True)
        activities = tuple(item[1] for item in activities_with_sort[:8])
        return DashboardSnapshot(
            metrics=metrics,
            sales_points=sales_points,
            stock_breakdown=stock_breakdown,
            alerts=tuple(alerts),
            activities=activities,
            consignments=tuple(summaries),
            currency_title=currency_title,
        )
