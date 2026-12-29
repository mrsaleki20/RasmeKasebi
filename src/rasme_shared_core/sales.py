"""دفتر فروش مستقل رسم کاسبی — مرحله دهم.

فاکتورهای فروش از موجودی قابل برداشتِ منابع امانی یا خریداری‌شده کسر می‌شوند.
هر تخصیص خروجی، رویداد یکتا در outbox دارد تا تلاش مجدد موجودی را دوباره کم نکند.
"""
import json
import os
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, date, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from .persian_text import normalize_persian_display, rtl_text_run, search_matches, to_standard_digits, to_persian_digits, to_standard_decimal_text
from .sales_workflow import calculate_sales_invoice
from .diagnostics import diagnostic_timed
from .numbering import (DOCUMENT_PREFIXES, gregorian_to_jalali_parts, jalali_date_key,
                       normalize_party_code, document_number_prefix, document_number_matches,
                       next_number_for_party, advance_sequence_for_party)
from rasme_kasebi_persian.core.jalali import jalali_to_gregorian
from .fiscal_lock import guard_document, guard_payload

SCHEMA_VERSION = 20


def _id():
    return str(uuid.uuid4())


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _digits(value):
    return to_standard_decimal_text(str(value if value is not None else "")).replace("،", "")


def _decimal(value, label, positive=False):
    try:
        result = Decimal(_digits(value))
    except (InvalidOperation, TypeError, ValueError):
        raise SalesValidationError("مقدار «{}» معتبر نیست.".format(label))
    if not result.is_finite() or (positive and result <= 0) or (not positive and result < 0):
        raise SalesValidationError("مقدار «{}» معتبر نیست.".format(label))
    return result


def _decimal_text(value):
    value = value if isinstance(value, Decimal) else Decimal(str(value))
    return format(value.normalize(), "f") if value else "0"


def _amount(value, label="مبلغ"):
    raw = _digits(value)
    if not raw:
        return 0
    if not raw.isdigit():
        raise SalesValidationError("{} باید عدد صحیح و بدون علامت منفی باشد.".format(label))
    result = int(raw)
    if result > 9_000_000_000_000_000_000:
        raise SalesValidationError("{} بیش از حد مجاز است.".format(label))
    return result


def _gregorian_date(value):
    try:
        return date.fromisoformat(str(value or "").strip())
    except Exception:
        raise SalesValidationError("تاریخ میلادی پشتیبان معتبر نیست.")


def _normalize_valid_until(value, invoice_date, required=False):
    raw = to_standard_digits(str(value or "")).replace("-", "/").replace(".", "/").strip()
    if not raw:
        if required:
            raise SalesValidationError("تاریخ اعتبار پیش‌فاکتور را از تقویم انتخاب کنید.")
        return ""
    parts = raw.split("/")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        raise SalesValidationError("تاریخ اعتبار باید به شکل سال/ماه/روز شمسی انتخاب شود.")
    try:
        year, month, day = (int(part) for part in parts)
        parsed = jalali_to_gregorian(year, month, day)
    except Exception:
        raise SalesValidationError("تاریخ اعتبار پیش‌فاکتور معتبر نیست.")
    if invoice_date and parsed < invoice_date:
        raise SalesValidationError("تاریخ اعتبار پیش‌فاکتور نمی‌تواند قبل از تاریخ صدور آن باشد.")
    return to_persian_digits("{:04d}/{:02d}/{:02d}".format(year, month, day))


def _is_generic_inventory_cargo_mark(value):
    """Recognize legacy source labels that are not actual cargo marks."""
    raw = normalize_persian_display(str(value or "")).strip()
    raw = re.sub(r"\s+", " ", raw)
    if not raw:
        return True
    if raw in ("ملکی", "موجودی فروشگاه", "فروشگاه"):
        return True
    return bool(re.fullmatch(r"(?:ملکی|موجودی فروشگاه)\s*\([^()]*\)", raw))


def format_invoice_cargo_mark_preview(value):
    """Display a source mark in the invoice editor, including missing-mark status."""
    raw = normalize_persian_display(str(value or "")).strip()
    if _is_generic_inventory_cargo_mark(raw):
        return "علامت ثبت نشده"
    return format_cargo_mark_display(raw)


def format_allocation_cargo_mark(allocations, base_unit_name=""):
    """Return cargo marks only; quantities and units belong in their own columns.

    ``base_unit_name`` is retained for compatibility with callers from older
    releases. A cargo mark is an identifier/label, not a quantity display, so
    neither the allocation amount nor its unit is appended here.
    """
    allocations = list(allocations or ())
    if not allocations:
        return "تخصیص نشده"
    parts = []
    seen = set()
    for allocation in allocations:
        row = dict(allocation or {})
        mark = normalize_persian_display(str(row.get("cargo_mark_snapshot") or "")).strip()
        label = "علامت ثبت نشده" if _is_generic_inventory_cargo_mark(mark) else format_cargo_mark_display(mark)
        label = normalize_persian_display(str(label or "")).strip() or "علامت ثبت نشده"
        # If the same mark appears on several source allocations, show it once.
        # Quantities are available in the separate source/quantity fields.
        key = label.casefold()
        if key in seen:
            continue
        seen.add(key)
        parts.append(label)
    return "؛ ".join(parts) or "علامت ثبت نشده"


RETURN_STOCK_STATES = ("قابل برداشت", "قرنطینه", "ضایعات")


def return_stock_state_summary(allocations, default_state="قرنطینه", base_unit_name=""):
    """Summarize returned quantity by disposition for reports and owner files.

    The quantity in each allocation is in the product base unit. This is a
    display helper only; inventory movements are persisted individually per
    allocation and stock state by the return outbox.
    """
    totals = {state: Decimal("0") for state in RETURN_STOCK_STATES}
    for raw in list(allocations or ()):
        allocation = dict(raw or {})
        state = str(allocation.get("stock_state") or default_state or "قرنطینه").strip()
        if state not in RETURN_STOCK_STATES:
            state = default_state if default_state in RETURN_STOCK_STATES else "قرنطینه"
        try:
            quantity = Decimal(str(allocation.get("base_quantity") or "0"))
        except Exception:
            quantity = Decimal("0")
        if quantity > 0 and quantity.is_finite():
            totals[state] += quantity
    chunks = []
    for state in RETURN_STOCK_STATES:
        quantity = totals[state]
        if quantity <= 0:
            continue
        quantity_text = to_persian_digits(format(quantity.normalize(), "f").replace(".", "٫"))
        unit = normalize_persian_display(str(base_unit_name or "")).strip()
        amount = "{}{}".format(quantity_text, (" " + unit) if unit else "")
        chunks.append("{}: {}".format(state, amount))
    return "؛ ".join(chunks) if chunks else (str(default_state or "قرنطینه"))


def format_inventory_source_type_display(source_type):
    """Return the approved user-facing label for an inventory source type."""
    normalized = normalize_persian_display(str(source_type or "")).strip()
    if normalized in ("خرید", "ملکی", "موجودی فروشگاه", "فروشگاه"):
        return "موجودی فروشگاه"
    if normalized in ("امانی", "بار امانی"):
        return "امانی"
    return normalized or "نامشخص"


def _keep_balanced_round_parentheses(value):
    """Keep only matched round brackets in a display string.

    Some historical RTL snapshots contain an unmatched wrapper parenthesis
    around an otherwise valid cargo mark, e.g. ``بار (۲ گونی)``. Removing
    unmatched brackets keeps the quantity pair intact without changing data.
    """
    text = str(value or "")
    stack = []
    matched = set()
    for index, char in enumerate(text):
        if char == "(":
            stack.append(index)
        elif char == ")" and stack:
            opening = stack.pop()
            matched.add(opening)
            matched.add(index)
    return "".join(
        char for index, char in enumerate(text)
        if char not in "()" or index in matched
    )



def _strip_redundant_outer_parentheses(value):
    """Remove only wrapper pairs that enclose the complete display string."""
    text = str(value or "").strip()
    while len(text) >= 2 and text[0] == "(" and text[-1] == ")":
        depth = 0
        maximum_depth = 0
        outer_pair_closes_at_end = True
        for index, char in enumerate(text):
            if char == "(":
                depth += 1
                maximum_depth = max(maximum_depth, depth)
            elif char == ")":
                depth -= 1
                if depth < 0:
                    outer_pair_closes_at_end = False
                    break
                if depth == 0 and index != len(text) - 1:
                    outer_pair_closes_at_end = False
                    break
        # A single pair may be part of the user's cargo-mark name. Only
        # collapse an outer pair when it wraps another parenthesized part.
        if not outer_pair_closes_at_end or depth != 0 or maximum_depth <= 1:
            break
        text = text[1:-1].strip()
    return text

def format_cargo_mark_display(value):
    """Normalize cargo marks for Persian RTL forms, reports and printouts.

    The formatter repairs historical ``ملکی`` labels and unmatched wrapper
    parentheses, converts every visible numeral to Persian, and adds an RTL
    mark for old Tk/HTML rendering. It never writes the normalized text back
    to saved records.
    """
    raw = normalize_persian_display(str(value or "")).strip()
    if not raw:
        return "—"
    raw = _keep_balanced_round_parentheses(raw)
    raw = _strip_redundant_outer_parentheses(raw)
    # Repair each old owned-stock segment independently, including summaries
    # containing more than one allocation. Capture the complete content inside
    # the quantity parentheses so units are not displaced by bidi layout.
    quantity_pattern = re.compile(r"(?P<prefix>\s*)\(*[ \t]*ملکی\s*\(\s*([^()]*)\s*\)\s*\)*")
    raw = quantity_pattern.sub(
        lambda match: "{}موجودی فروشگاه ({})".format(match.group("prefix"), match.group(2).strip()), raw,
    )
    raw = re.sub(r"(?P<prefix>\s*)ملکی\b", lambda match: match.group("prefix") + "موجودی فروشگاه", raw)
    raw = _keep_balanced_round_parentheses(raw)
    raw = _strip_redundant_outer_parentheses(raw)
    return rtl_text_run(normalize_persian_display(raw))


def format_public_cargo_mark_display(value):
    """Format only genuine cargo marks for customer-facing documents/reports.

    Historical owned-stock rows sometimes stored ``ملکی`` or
    ``موجودی فروشگاه`` in the cargo-mark field. These are source classifications,
    not cargo marks; suppress those segments entirely while preserving genuine
    marks in mixed allocations.
    """
    raw = normalize_persian_display(str(value or "")).strip()
    if not raw:
        return "—"
    segments = re.split(r"\s*[؛;]\s*", raw)
    visible = []
    for segment in segments:
        segment = normalize_persian_display(segment).strip()
        if not segment:
            continue
        if "موجودی فروشگاه" in segment or re.search(r"(?:^|[\s(])ملکی(?=$|[\s(؛;])", segment):
            continue
        visible.append(format_cargo_mark_display(segment))
    return "؛ ".join(visible) if visible else "—"


def _weight_unit_factor_to_kg(unit):
    if not unit or unit.get("dimension") != "وزن":
        return None
    name = normalize_persian_display(unit.get("name") or unit.get("symbol") or "").strip()
    factors = {"گرم": Decimal("0.001"), "کیلوگرم": Decimal("1"), "تن": Decimal("1000"),
               "میلی‌گرم": Decimal("0.000001")}
    if name in factors:
        return factors[name]
    factor = unit.get("weight_to_kg_factor")
    if factor in (None, ""):
        factor = unit.get("factor_to_kg")  # سازگاری با رکوردهای قدیمی
    try:
        return Decimal(to_standard_decimal_text(factor)) if factor not in (None, "") else None
    except Exception:
        return None


def compute_gross_weight_kg(net_kg, package_count, tare_per_package_kg):
    """وزن ناخالص = وزن خالص + تعداد بسته × وزن ظرف هر بسته (کیلوگرم).

    مثال: ۱ کیلوگرم خالص و ظرف ۰٫۱۱۰ کیلوگرمی برای یک بسته،
    وزن ناخالص ۱٫۱۱۰ کیلوگرم است.
    """
    net = Decimal(str(net_kg))
    count = Decimal(str(package_count))
    tare_each = Decimal(str(tare_per_package_kg))
    if tare_each < 0:
        raise ValueError("وزن ظرف هر بسته نمی‌تواند منفی باشد.")
    return net + count * tare_each


class SalesValidationError(ValueError):
    """خطای قواعد ثبت فروش."""


class SalesDatabase(object):
    def __init__(self, path):
        self.path = str(path)
        if self.path != ":memory:":
            parent = os.path.dirname(os.path.abspath(self.path))
            if parent and not os.path.isdir(parent):
                os.makedirs(parent)
        self.connection = sqlite3.connect(self.path, timeout=20, isolation_level=None, check_same_thread=False)
        self.connection.row_factory = sqlite3.Row
        self.connection.create_function(
            "rasme_search_matches", -1,
            lambda query, *values: 1 if search_matches(query, *values) else 0,
        )
        self.connection.execute("PRAGMA foreign_keys=ON")
        self.connection.execute("PRAGMA busy_timeout=20000")
        if self.path != ":memory:":
            self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute("PRAGMA synchronous=FULL")

    @contextmanager
    def transaction(self):
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            yield self.connection
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise

    def initialize(self, now_text=None):
        now_text = now_text or _now()
        with self.transaction() as conn:
            current = int(conn.execute("PRAGMA user_version").fetchone()[0])
            if current > SCHEMA_VERSION:
                raise RuntimeError("ساختار دفتر فروش از نسخه برنامه جدیدتر است.")
            conn.execute("""CREATE TABLE IF NOT EXISTS sales_schema_migrations(
                version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL, description TEXT NOT NULL)""")
            if current < 1:
                conn.execute("""CREATE TABLE sales_invoices(
                    id TEXT PRIMARY KEY, document_no TEXT NOT NULL UNIQUE,
                    jalali_date TEXT NOT NULL, gregorian_date TEXT NOT NULL,
                    customer_party_id TEXT NOT NULL, customer_name_snapshot TEXT NOT NULL,
                    customer_identity_snapshot TEXT NOT NULL DEFAULT '',
                    warehouse_id TEXT NOT NULL, warehouse_name_snapshot TEXT NOT NULL,
                    base_currency TEXT NOT NULL CHECK(base_currency IN ('IRR','IRT')),
                    status TEXT NOT NULL CHECK(status IN ('پیش‌نویس','تأییدشده','لغوشده')),
                    gross_minor INTEGER NOT NULL DEFAULT 0, line_discount_minor INTEGER NOT NULL DEFAULT 0,
                    document_discount_minor INTEGER NOT NULL DEFAULT 0, customer_club_discount_minor INTEGER NOT NULL DEFAULT 0,
                    customer_club_credit_minor INTEGER NOT NULL DEFAULT 0,
                    freight_minor INTEGER NOT NULL DEFAULT 0,
                    vat_amount_minor INTEGER NOT NULL DEFAULT 0, output_vat_minor INTEGER NOT NULL DEFAULT 0,
                    final_amount_minor INTEGER NOT NULL DEFAULT 0, notes TEXT NOT NULL DEFAULT '',
                    inventory_sync_status TEXT NOT NULL DEFAULT 'بدون نیاز',
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    created_by_user_id TEXT NOT NULL, updated_by_user_id TEXT NOT NULL,
                    confirmed_at TEXT, confirmed_by_user_id TEXT,
                    cancelled_at TEXT, cancelled_by_user_id TEXT, cancellation_reason TEXT NOT NULL DEFAULT ''
                )""")
                conn.execute("CREATE INDEX ix_sales_invoice_date ON sales_invoices(gregorian_date,created_at)")
                conn.execute("""CREATE TABLE sales_invoice_lines(
                    id TEXT PRIMARY KEY, invoice_id TEXT NOT NULL, line_no INTEGER NOT NULL,
                    product_id TEXT NOT NULL, product_code_snapshot TEXT NOT NULL DEFAULT '',
                    product_name_snapshot TEXT NOT NULL, sale_unit_id TEXT NOT NULL,
                    sale_unit_name_snapshot TEXT NOT NULL, conversion_mode TEXT NOT NULL DEFAULT 'ثابت',
                    factor_to_base_snapshot TEXT, sale_quantity TEXT NOT NULL,
                    base_unit_id TEXT NOT NULL, base_unit_name_snapshot TEXT NOT NULL,
                    base_quantity TEXT NOT NULL, sale_weight_value_snapshot TEXT NOT NULL DEFAULT '',
                    sale_weight_unit_id TEXT NOT NULL DEFAULT '', sale_weight_unit_name_snapshot TEXT NOT NULL DEFAULT '',
                    price_basis_mode TEXT NOT NULL DEFAULT 'وزن', cargo_mark TEXT NOT NULL DEFAULT '',
                    unit_price_minor INTEGER NOT NULL, gross_minor INTEGER NOT NULL DEFAULT 0,
                    line_discount_minor INTEGER NOT NULL DEFAULT 0, document_discount_allocated_minor INTEGER NOT NULL DEFAULT 0,
                    net_tax_basis_minor INTEGER NOT NULL DEFAULT 0, tax_category TEXT NOT NULL DEFAULT 'taxable',
                    vat_rate_snapshot TEXT NOT NULL DEFAULT '0', vat_amount_minor INTEGER NOT NULL DEFAULT 0,
                    notes TEXT NOT NULL DEFAULT '', allocations_json TEXT NOT NULL DEFAULT '[]',
                    FOREIGN KEY(invoice_id) REFERENCES sales_invoices(id) ON DELETE RESTRICT,
                    UNIQUE(invoice_id,line_no)
                )""")
                conn.execute("CREATE INDEX ix_sales_lines_invoice ON sales_invoice_lines(invoice_id,line_no)")
                conn.execute("""CREATE TABLE sales_proformas(
                    id TEXT PRIMARY KEY, document_no TEXT NOT NULL UNIQUE,
                    jalali_date TEXT NOT NULL, gregorian_date TEXT NOT NULL, valid_until TEXT NOT NULL DEFAULT '',
                    customer_party_id TEXT NOT NULL, customer_name_snapshot TEXT NOT NULL,
                    customer_identity_snapshot TEXT NOT NULL DEFAULT '', warehouse_id TEXT NOT NULL,
                    warehouse_name_snapshot TEXT NOT NULL, base_currency TEXT NOT NULL CHECK(base_currency IN ('IRR','IRT')),
                    status TEXT NOT NULL CHECK(status IN ('پیش‌نویس','صادرشده','تبدیل‌شده','لغوشده')),
                    gross_minor INTEGER NOT NULL DEFAULT 0, line_discount_minor INTEGER NOT NULL DEFAULT 0,
                    document_discount_minor INTEGER NOT NULL DEFAULT 0, freight_minor INTEGER NOT NULL DEFAULT 0,
                    vat_amount_minor INTEGER NOT NULL DEFAULT 0, final_amount_minor INTEGER NOT NULL DEFAULT 0,
                    notes TEXT NOT NULL DEFAULT '', payload_json TEXT NOT NULL DEFAULT '{}',
                    converted_invoice_id TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    created_by_user_id TEXT NOT NULL, updated_by_user_id TEXT NOT NULL,
                    issued_at TEXT, issued_by_user_id TEXT, cancelled_at TEXT, cancelled_by_user_id TEXT,
                    cancellation_reason TEXT NOT NULL DEFAULT '',
                    FOREIGN KEY(converted_invoice_id) REFERENCES sales_invoices(id) ON DELETE RESTRICT
                )""")
                conn.execute("CREATE INDEX ix_sales_proforma_date ON sales_proformas(gregorian_date,created_at)")
                conn.execute("""CREATE TABLE sales_outbox(
                    id TEXT PRIMARY KEY, event_type TEXT NOT NULL CHECK(event_type='خروج فروش'),
                    reference_id TEXT NOT NULL, reference_line_id TEXT NOT NULL,
                    payload_json TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'در انتظار',
                    attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL, processed_at TEXT
                )""")
                conn.execute("CREATE INDEX ix_sales_outbox_status ON sales_outbox(status,created_at)")
                conn.execute("""CREATE TABLE sales_audit(
                    id TEXT PRIMARY KEY, document_type TEXT NOT NULL, document_id TEXT NOT NULL,
                    occurred_at TEXT NOT NULL, actor_user_id TEXT NOT NULL,
                    event_type TEXT NOT NULL, details_json TEXT NOT NULL DEFAULT '{}'
                )""")
                conn.execute("CREATE INDEX ix_sales_audit_doc ON sales_audit(document_type,document_id,occurred_at)")
                conn.execute("""CREATE TRIGGER trg_sales_invoices_no_delete BEFORE DELETE ON sales_invoices BEGIN
                    SELECT RAISE(ABORT,'sales records cannot be physically deleted'); END""")
                conn.execute("""CREATE TRIGGER trg_sales_proformas_no_delete BEFORE DELETE ON sales_proformas BEGIN
                    SELECT RAISE(ABORT,'sales records cannot be physically deleted'); END""")
                conn.execute("""CREATE TRIGGER trg_sales_invoice_lines_draft_insert BEFORE INSERT ON sales_invoice_lines
                    WHEN (SELECT status FROM sales_invoices WHERE id=NEW.invoice_id)<>'پیش‌نویس'
                    BEGIN SELECT RAISE(ABORT,'sales lines can be added only to drafts'); END""")
                conn.execute("""CREATE TRIGGER trg_sales_invoice_lines_confirmed_update BEFORE UPDATE ON sales_invoice_lines
                    WHEN (SELECT status FROM sales_invoices WHERE id=OLD.invoice_id)<>'پیش‌نویس'
                    BEGIN SELECT RAISE(ABORT,'confirmed sales lines are immutable'); END""")
                conn.execute("""CREATE TRIGGER trg_sales_invoice_lines_confirmed_delete BEFORE DELETE ON sales_invoice_lines
                    WHEN (SELECT status FROM sales_invoices WHERE id=OLD.invoice_id)<>'پیش‌نویس'
                    BEGIN SELECT RAISE(ABORT,'confirmed sales lines are immutable'); END""")
                conn.execute("INSERT INTO sales_schema_migrations(version,applied_at,description) VALUES(1,?,?)",
                             (now_text, "دفتر مستقل فاکتور فروش و پیش‌فاکتور با رویداد خروج موجودی و سابقه غیرقابل حذف"))
                conn.execute("PRAGMA user_version=1")
                current = 1
            if current < 2:
                conn.execute("""CREATE TABLE IF NOT EXISTS sales_transport_costs(
                    id TEXT PRIMARY KEY, invoice_id TEXT NOT NULL, leg_code TEXT NOT NULL,
                    calculation_mode TEXT NOT NULL, input_value TEXT NOT NULL,
                    calculation_basis INTEGER NOT NULL DEFAULT 0, total_amount INTEGER NOT NULL DEFAULT 0,
                    actual_payer_type TEXT NOT NULL, bearer_mode TEXT NOT NULL,
                    allocation_mode TEXT NOT NULL, customer_share_percent TEXT NOT NULL DEFAULT '0',
                    shop_share_percent TEXT NOT NULL DEFAULT '0', customer_share_amount INTEGER NOT NULL DEFAULT 0,
                    shop_share_amount INTEGER NOT NULL DEFAULT 0, notes TEXT NOT NULL DEFAULT '',
                    FOREIGN KEY(invoice_id) REFERENCES sales_invoices(id) ON DELETE RESTRICT,
                    UNIQUE(invoice_id,leg_code)
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_sales_transport_invoice ON sales_transport_costs(invoice_id)")
                conn.execute("INSERT INTO sales_schema_migrations(version,applied_at,description) VALUES(2,?,?)",
                             (now_text, "هزینه حمل دو مسیر و تفکیک سهم مشتری و فروشگاه"))
                conn.execute("PRAGMA user_version=2")
                current = 2
            if current < 3:
                conn.execute("""CREATE TABLE IF NOT EXISTS sales_commission_entries(
                    id TEXT PRIMARY KEY,
                    invoice_id TEXT NOT NULL,
                    invoice_no_snapshot TEXT NOT NULL,
                    invoice_line_id TEXT NOT NULL,
                    source_id TEXT NOT NULL,
                    source_type_snapshot TEXT NOT NULL,
                    source_document_no_snapshot TEXT NOT NULL DEFAULT '',
                    consignment_id_snapshot TEXT NOT NULL DEFAULT '',
                    owner_party_id TEXT NOT NULL DEFAULT '',
                    owner_name_snapshot TEXT NOT NULL DEFAULT '',
                    customer_party_id TEXT NOT NULL,
                    customer_name_snapshot TEXT NOT NULL,
                    product_id TEXT NOT NULL,
                    product_name_snapshot TEXT NOT NULL,
                    cargo_mark_snapshot TEXT NOT NULL DEFAULT '',
                    sold_base_quantity TEXT NOT NULL,
                    base_unit_name_snapshot TEXT NOT NULL,
                    commission_quantity TEXT NOT NULL DEFAULT '0',
                    commission_unit_name_snapshot TEXT NOT NULL DEFAULT '',
                    allocated_net_sale_minor INTEGER NOT NULL,
                    unit_price_minor INTEGER NOT NULL,
                    price_basis_mode TEXT NOT NULL,
                    pricing_unit_name_snapshot TEXT NOT NULL,
                    net_sale_per_base_unit TEXT NOT NULL,
                    commission_mode TEXT NOT NULL,
                    commission_value TEXT NOT NULL,
                    commission_amount_minor INTEGER NOT NULL,
                    owner_payable_minor INTEGER NOT NULL,
                    shop_margin_minor INTEGER NOT NULL,
                    currency TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    actor_user_id TEXT NOT NULL,
                    FOREIGN KEY(invoice_id) REFERENCES sales_invoices(id) ON DELETE RESTRICT,
                    FOREIGN KEY(invoice_line_id) REFERENCES sales_invoice_lines(id) ON DELETE RESTRICT,
                    UNIQUE(invoice_line_id,source_id)
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_sales_commission_owner_date ON sales_commission_entries(owner_party_id,created_at)")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_sales_commission_source ON sales_commission_entries(source_id,created_at)")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_sales_commission_invoice ON sales_commission_entries(invoice_id,invoice_line_id)")
                conn.execute("CREATE TRIGGER IF NOT EXISTS trg_sales_commission_no_update BEFORE UPDATE ON sales_commission_entries BEGIN SELECT RAISE(ABORT,'sales commission entries are immutable'); END")
                conn.execute("CREATE TRIGGER IF NOT EXISTS trg_sales_commission_no_delete BEFORE DELETE ON sales_commission_entries BEGIN SELECT RAISE(ABORT,'sales commission entries are immutable'); END")
                conn.execute("INSERT INTO sales_schema_migrations(version,applied_at,description) VALUES(3,?,?)",
                             (now_text, "دفتر تغییرناپذیر سهم صاحب بار و حق‌العمل فروش در سطح هر منبع"))
                conn.execute("PRAGMA user_version=3")
                current = 3
            if current < 4:
                conn.execute("""CREATE TABLE IF NOT EXISTS sales_returns(
                    id TEXT PRIMARY KEY, document_no TEXT NOT NULL UNIQUE,
                    jalali_date TEXT NOT NULL, gregorian_date TEXT NOT NULL,
                    sales_invoice_id TEXT NOT NULL, sales_document_no_snapshot TEXT NOT NULL,
                    customer_party_id TEXT NOT NULL, customer_name_snapshot TEXT NOT NULL,
                    warehouse_id TEXT NOT NULL, warehouse_name_snapshot TEXT NOT NULL,
                    base_currency TEXT NOT NULL CHECK(base_currency IN ('IRR','IRT')),
                    status TEXT NOT NULL CHECK(status IN ('تأییدشده')),
                    net_credit_minor INTEGER NOT NULL DEFAULT 0,
                    vat_credit_minor INTEGER NOT NULL DEFAULT 0,
                    customer_credit_minor INTEGER NOT NULL DEFAULT 0,
                    reason TEXT NOT NULL, inventory_sync_status TEXT NOT NULL DEFAULT 'در انتظار ثبت',
                    created_at TEXT NOT NULL, created_by_user_id TEXT NOT NULL,
                    FOREIGN KEY(sales_invoice_id) REFERENCES sales_invoices(id) ON DELETE RESTRICT
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_sales_returns_invoice ON sales_returns(sales_invoice_id)")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_sales_returns_date ON sales_returns(gregorian_date,created_at,document_no)")
                conn.execute("""CREATE TABLE IF NOT EXISTS sales_return_lines(
                    id TEXT PRIMARY KEY, return_id TEXT NOT NULL, sales_line_id TEXT NOT NULL,
                    product_id TEXT NOT NULL, product_name_snapshot TEXT NOT NULL,
                    returned_base_quantity TEXT NOT NULL, base_unit_name_snapshot TEXT NOT NULL,
                    returned_sale_quantity TEXT NOT NULL, sale_unit_name_snapshot TEXT NOT NULL,
                    returned_weight_value_snapshot TEXT NOT NULL DEFAULT '',
                    weight_unit_name_snapshot TEXT NOT NULL DEFAULT '', stock_state TEXT NOT NULL,
                    tax_category TEXT NOT NULL DEFAULT 'taxable',
                    net_credit_minor INTEGER NOT NULL DEFAULT 0, vat_credit_minor INTEGER NOT NULL DEFAULT 0,
                    customer_credit_minor INTEGER NOT NULL DEFAULT 0,
                    allocations_json TEXT NOT NULL DEFAULT '[]',
                    FOREIGN KEY(return_id) REFERENCES sales_returns(id) ON DELETE RESTRICT,
                    FOREIGN KEY(sales_line_id) REFERENCES sales_invoice_lines(id) ON DELETE RESTRICT
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_sales_return_lines_sales_line ON sales_return_lines(sales_line_id)")
                conn.execute("""CREATE TABLE IF NOT EXISTS sales_return_outbox(
                    id TEXT PRIMARY KEY, event_type TEXT NOT NULL CHECK(event_type='برگشت فروش'),
                    reference_id TEXT NOT NULL, reference_line_id TEXT NOT NULL,
                    payload_json TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'در انتظار',
                    attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL, processed_at TEXT,
                    FOREIGN KEY(reference_id) REFERENCES sales_returns(id) ON DELETE RESTRICT
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_sales_return_outbox_status ON sales_return_outbox(status,created_at)")
                conn.execute("""CREATE TABLE IF NOT EXISTS sales_return_commission_adjustments(
                    id TEXT PRIMARY KEY, return_id TEXT NOT NULL, return_line_id TEXT NOT NULL,
                    sales_line_id TEXT NOT NULL, source_id TEXT NOT NULL,
                    owner_party_id TEXT NOT NULL DEFAULT '', owner_name_snapshot TEXT NOT NULL DEFAULT '',
                    cargo_mark_snapshot TEXT NOT NULL DEFAULT '', returned_base_quantity TEXT NOT NULL,
                    net_credit_minor INTEGER NOT NULL DEFAULT 0,
                    commission_reversal_minor INTEGER NOT NULL DEFAULT 0,
                    owner_payable_reversal_minor INTEGER NOT NULL DEFAULT 0,
                    shop_margin_reversal_minor INTEGER NOT NULL DEFAULT 0,
                    currency TEXT NOT NULL, created_at TEXT NOT NULL, actor_user_id TEXT NOT NULL,
                    FOREIGN KEY(return_id) REFERENCES sales_returns(id) ON DELETE RESTRICT,
                    FOREIGN KEY(return_line_id) REFERENCES sales_return_lines(id) ON DELETE RESTRICT,
                    FOREIGN KEY(sales_line_id) REFERENCES sales_invoice_lines(id) ON DELETE RESTRICT
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_sales_return_commission_owner ON sales_return_commission_adjustments(owner_party_id,created_at)")
                conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_sales_returns_no_update BEFORE UPDATE ON sales_returns
                    WHEN OLD.id IS NOT NEW.id OR OLD.document_no IS NOT NEW.document_no
                      OR OLD.jalali_date IS NOT NEW.jalali_date OR OLD.gregorian_date IS NOT NEW.gregorian_date
                      OR OLD.sales_invoice_id IS NOT NEW.sales_invoice_id
                      OR OLD.sales_document_no_snapshot IS NOT NEW.sales_document_no_snapshot
                      OR OLD.customer_party_id IS NOT NEW.customer_party_id
                      OR OLD.customer_name_snapshot IS NOT NEW.customer_name_snapshot
                      OR OLD.warehouse_id IS NOT NEW.warehouse_id
                      OR OLD.warehouse_name_snapshot IS NOT NEW.warehouse_name_snapshot
                      OR OLD.base_currency IS NOT NEW.base_currency OR OLD.status IS NOT NEW.status
                      OR OLD.net_credit_minor IS NOT NEW.net_credit_minor
                      OR OLD.vat_credit_minor IS NOT NEW.vat_credit_minor
                      OR OLD.customer_credit_minor IS NOT NEW.customer_credit_minor
                      OR OLD.reason IS NOT NEW.reason OR OLD.created_at IS NOT NEW.created_at
                      OR OLD.created_by_user_id IS NOT NEW.created_by_user_id
                    BEGIN SELECT RAISE(ABORT,'confirmed sales return business fields are immutable'); END""")
                conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_sales_returns_no_delete BEFORE DELETE ON sales_returns
                    BEGIN SELECT RAISE(ABORT,'sales returns cannot be physically deleted'); END""")
                conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_sales_return_lines_no_update BEFORE UPDATE ON sales_return_lines
                    BEGIN SELECT RAISE(ABORT,'sales return lines are immutable'); END""")
                conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_sales_return_lines_no_delete BEFORE DELETE ON sales_return_lines
                    BEGIN SELECT RAISE(ABORT,'sales return lines cannot be physically deleted'); END""")
                conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_sales_return_commission_no_update BEFORE UPDATE ON sales_return_commission_adjustments
                    BEGIN SELECT RAISE(ABORT,'sales return commission adjustments are immutable'); END""")
                conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_sales_return_commission_no_delete BEFORE DELETE ON sales_return_commission_adjustments
                    BEGIN SELECT RAISE(ABORT,'sales return commission adjustments cannot be physically deleted'); END""")
                conn.execute("""CREATE TABLE IF NOT EXISTS sales_delivery_notes(
                    id TEXT PRIMARY KEY, document_no TEXT NOT NULL UNIQUE,
                    jalali_date TEXT NOT NULL, gregorian_date TEXT NOT NULL,
                    sales_invoice_id TEXT NOT NULL, sales_document_no_snapshot TEXT NOT NULL,
                    customer_party_id TEXT NOT NULL, customer_name_snapshot TEXT NOT NULL,
                    warehouse_id TEXT NOT NULL, warehouse_name_snapshot TEXT NOT NULL,
                    receiver_name TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL CHECK(status IN ('قطعی')),
                    created_at TEXT NOT NULL, created_by_user_id TEXT NOT NULL,
                    FOREIGN KEY(sales_invoice_id) REFERENCES sales_invoices(id) ON DELETE RESTRICT
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_sales_delivery_invoice ON sales_delivery_notes(sales_invoice_id)")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_sales_delivery_date ON sales_delivery_notes(gregorian_date,created_at,document_no)")
                conn.execute("""CREATE TABLE IF NOT EXISTS sales_delivery_note_lines(
                    id TEXT PRIMARY KEY, delivery_note_id TEXT NOT NULL, sales_line_id TEXT NOT NULL,
                    product_id TEXT NOT NULL, product_name_snapshot TEXT NOT NULL,
                    delivered_base_quantity TEXT NOT NULL, base_unit_name_snapshot TEXT NOT NULL,
                    delivered_sale_quantity TEXT NOT NULL, sale_unit_name_snapshot TEXT NOT NULL,
                    cargo_mark_snapshot TEXT NOT NULL DEFAULT '', allocations_json TEXT NOT NULL DEFAULT '[]',
                    FOREIGN KEY(delivery_note_id) REFERENCES sales_delivery_notes(id) ON DELETE RESTRICT,
                    FOREIGN KEY(sales_line_id) REFERENCES sales_invoice_lines(id) ON DELETE RESTRICT
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_sales_delivery_lines_sales_line ON sales_delivery_note_lines(sales_line_id)")
                conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_sales_delivery_notes_no_update BEFORE UPDATE ON sales_delivery_notes
                    BEGIN SELECT RAISE(ABORT,'confirmed delivery notes are immutable'); END""")
                conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_sales_delivery_notes_no_delete BEFORE DELETE ON sales_delivery_notes
                    BEGIN SELECT RAISE(ABORT,'delivery notes cannot be physically deleted'); END""")
                conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_sales_delivery_lines_no_update BEFORE UPDATE ON sales_delivery_note_lines
                    BEGIN SELECT RAISE(ABORT,'delivery note lines are immutable'); END""")
                conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_sales_delivery_lines_no_delete BEFORE DELETE ON sales_delivery_note_lines
                    BEGIN SELECT RAISE(ABORT,'delivery note lines cannot be physically deleted'); END""")
                conn.execute("INSERT INTO sales_schema_migrations(version,applied_at,description) VALUES(4,?,?)",
                             (now_text, "برگشت قطعی فروش، اصلاح موجودی و تعهد صاحب بار، و حواله تحویل جزئی/کامل"))
                conn.execute("PRAGMA user_version=4")
            # Supports the batched dashboard/report join for return adjustments.
            if current < 5:
                for table in ("sales_invoices", "sales_proformas"):
                    columns = {row[1] for row in conn.execute("PRAGMA table_info({})".format(table)).fetchall()}
                    if "is_deleted" not in columns:
                        conn.execute("ALTER TABLE {} ADD COLUMN is_deleted INTEGER NOT NULL DEFAULT 0".format(table))
                    if "deleted_at" not in columns:
                        conn.execute("ALTER TABLE {} ADD COLUMN deleted_at TEXT".format(table))
                    if "deleted_by_user_id" not in columns:
                        conn.execute("ALTER TABLE {} ADD COLUMN deleted_by_user_id TEXT NOT NULL DEFAULT ''".format(table))
                conn.execute("CREATE INDEX IF NOT EXISTS ix_sales_invoice_deleted ON sales_invoices(is_deleted,status)")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_sales_proforma_deleted ON sales_proformas(is_deleted,status)")
                conn.execute("INSERT OR IGNORE INTO sales_schema_migrations(version,applied_at,description) VALUES(5,?,?)",
                             (now_text, "افزودن حذف نرم و قابل‌ردیابی پیش‌نویس‌ها و پیش‌فاکتورهای فروش"))
                conn.execute("PRAGMA user_version=5")
            # Supports the batched dashboard/report join for return adjustments.
            conn.execute("CREATE INDEX IF NOT EXISTS ix_sales_return_commission_line_source "
                         "ON sales_return_commission_adjustments(sales_line_id,source_id)")
            if current < 6:
                conn.execute("INSERT OR IGNORE INTO sales_schema_migrations(version,applied_at,description) VALUES(6,?,?)",
                             (now_text, "ثبت مسیر ویرایش نسخه‌دار فاکتور فروش قطعی با اصلاح جبرانی موجودی"))
                conn.execute("PRAGMA user_version=6")
            if current < 7:
                conn.execute("""CREATE TABLE IF NOT EXISTS sales_commission_revision_adjustments(
                    id TEXT PRIMARY KEY,
                    invoice_id TEXT NOT NULL,
                    revision_id TEXT NOT NULL,
                    invoice_line_id TEXT NOT NULL,
                    source_id TEXT NOT NULL,
                    owner_party_id TEXT NOT NULL DEFAULT '',
                    owner_name_snapshot TEXT NOT NULL DEFAULT '',
                    reversed_sold_base_quantity TEXT NOT NULL DEFAULT '0',
                    allocated_net_sale_delta_minor INTEGER NOT NULL DEFAULT 0,
                    commission_delta_minor INTEGER NOT NULL DEFAULT 0,
                    owner_payable_delta_minor INTEGER NOT NULL DEFAULT 0,
                    shop_margin_delta_minor INTEGER NOT NULL DEFAULT 0,
                    currency TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    actor_user_id TEXT NOT NULL
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_sales_commission_revision_invoice "
                             "ON sales_commission_revision_adjustments(invoice_id,revision_id)")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_sales_commission_revision_owner "
                             "ON sales_commission_revision_adjustments(owner_party_id,created_at)")
                conn.execute("CREATE TRIGGER IF NOT EXISTS trg_sales_commission_revision_no_update "
                             "BEFORE UPDATE ON sales_commission_revision_adjustments BEGIN "
                             "SELECT RAISE(ABORT,'sales commission revision adjustments are immutable'); END")
                conn.execute("CREATE TRIGGER IF NOT EXISTS trg_sales_commission_revision_no_delete "
                             "BEFORE DELETE ON sales_commission_revision_adjustments BEGIN "
                             "SELECT RAISE(ABORT,'sales commission revision adjustments cannot be deleted'); END")
                conn.execute("INSERT OR IGNORE INTO sales_schema_migrations(version,applied_at,description) VALUES(7,?,?)",
                             (now_text, "ثبت اصلاحات معکوس حق‌العمل در ویرایش نسخه‌دار فاکتور فروش"))
                conn.execute("PRAGMA user_version=7")
                current = 7
            if current < 8:
                line_columns = {row[1] for row in conn.execute("PRAGMA table_info(sales_invoice_lines)").fetchall()}
                for name, definition in (
                    ("package_id_snapshot", "TEXT NOT NULL DEFAULT ''"),
                    ("package_name_snapshot", "TEXT NOT NULL DEFAULT ''"),
                    ("package_type_name_snapshot", "TEXT NOT NULL DEFAULT ''"),
                    ("package_content_quantity_snapshot", "TEXT NOT NULL DEFAULT ''"),
                    ("package_content_unit_name_snapshot", "TEXT NOT NULL DEFAULT ''"),
                    ("package_base_quantity_per_package_snapshot", "TEXT NOT NULL DEFAULT ''"),
                ):
                    if name not in line_columns:
                        conn.execute("ALTER TABLE sales_invoice_lines ADD COLUMN {} {}".format(name, definition))
                conn.execute("INSERT OR IGNORE INTO sales_schema_migrations(version,applied_at,description) VALUES(8,?,?)",
                             (now_text, "ثبت مشخصات بسته‌بندی کالا به‌صورت snapshot در ردیف فاکتور فروش"))
                conn.execute("PRAGMA user_version=8")
                current = 8
            if current < 9:
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS ix_sales_invoice_register_status_date "
                    "ON sales_invoices(is_deleted,status,gregorian_date DESC,created_at DESC,document_no DESC)"
                )
                conn.execute(
                    "INSERT OR IGNORE INTO sales_schema_migrations(version,applied_at,description) "
                    "VALUES(9,?,?)",
                    (now_text, "بهینه‌سازی ترتیب و فیلتر فهرست فاکتورهای فروش"),
                )
                conn.execute("PRAGMA user_version=9")
                current = 9
            if current < 10:
                line_columns = {row[1] for row in conn.execute("PRAGMA table_info(sales_invoice_lines)").fetchall()}
                for name, definition in (
                    ("tare_per_package_grams_snapshot", "TEXT NOT NULL DEFAULT ''"),
                    ("gross_weight_kg_snapshot", "TEXT NOT NULL DEFAULT ''"),
                ):
                    if name not in line_columns:
                        conn.execute("ALTER TABLE sales_invoice_lines ADD COLUMN {} {}".format(name, definition))
                conn.execute("INSERT OR IGNORE INTO sales_schema_migrations(version,applied_at,description) VALUES(10,?,?)",
                             (now_text, "ثبت وزن ظرف هر بسته و وزن ناخالص در ردیف فاکتور فروش"))
                conn.execute("PRAGMA user_version=10")
                current = 10
            if current < 11:
                line_columns = {row[1] for row in conn.execute("PRAGMA table_info(sales_invoice_lines)").fetchall()}
                for name, definition in (
                    ("net_weight_kg_snapshot", "TEXT NOT NULL DEFAULT ''"),
                    ("tare_weight_kg_snapshot", "TEXT NOT NULL DEFAULT ''"),
                ):
                    if name not in line_columns:
                        conn.execute("ALTER TABLE sales_invoice_lines ADD COLUMN {} {}".format(name, definition))
                conn.execute("INSERT OR IGNORE INTO sales_schema_migrations(version,applied_at,description) VALUES(11,?,?)",
                             (now_text, "ثبت یکپارچه وزن خالص، وزن ظرف و وزن ناخالص در فاکتور فروش"))
                conn.execute("PRAGMA user_version=11")
                current = 11
            if current < 12:
                line_columns = {row[1] for row in conn.execute("PRAGMA table_info(sales_invoice_lines)").fetchall()}
                if "container_count_snapshot" not in line_columns:
                    conn.execute("ALTER TABLE sales_invoice_lines ADD COLUMN container_count_snapshot TEXT NOT NULL DEFAULT ''")
                conn.execute("INSERT OR IGNORE INTO sales_schema_migrations(version,applied_at,description) VALUES(12,?,?)",
                             (now_text, "ثبت تعداد ظرف در ردیف فاکتور فروش برای محاسبه دقیق وزن ناخالص"))
                conn.execute("PRAGMA user_version=12")
                current = 12
            if current < 13:
                invoice_columns = {row[1] for row in conn.execute("PRAGMA table_info(sales_invoices)").fetchall()}
                if "customer_club_discount_minor" not in invoice_columns:
                    conn.execute("ALTER TABLE sales_invoices ADD COLUMN customer_club_discount_minor INTEGER NOT NULL DEFAULT 0")
                conn.execute("INSERT OR IGNORE INTO sales_schema_migrations(version,applied_at,description) VALUES(13,?,?)",
                             (now_text, "ثبت مستقل مبلغ اعتبار تخفیف باشگاه اعمال‌شده در فاکتور فروش"))
                conn.execute("PRAGMA user_version=13")
                current = 13
            if current < 14:
                invoice_columns = {row[1] for row in conn.execute("PRAGMA table_info(sales_invoices)").fetchall()}
                if "customer_club_credit_minor" not in invoice_columns:
                    conn.execute("ALTER TABLE sales_invoices ADD COLUMN customer_club_credit_minor INTEGER NOT NULL DEFAULT 0")
                conn.execute("INSERT OR IGNORE INTO sales_schema_migrations(version,applied_at,description) VALUES(14,?,?)",
                             (now_text, "ثبت مستقل مبلغ اعتبار خرید باشگاه تخصیص‌یافته به فاکتور فروش"))
                conn.execute("PRAGMA user_version=14")
            if current < 15:
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS ix_sales_proforma_register_date "
                    "ON sales_proformas(is_deleted,gregorian_date DESC,created_at DESC,document_no DESC)"
                )
                conn.execute(
                    "INSERT OR IGNORE INTO sales_schema_migrations(version,applied_at,description) "
                    "VALUES(15,?,?)",
                    (now_text, "بهینه‌سازی ایندکس ترتیب دفتر پیش‌فاکتورهای فروش"),
                )
                conn.execute("PRAGMA user_version=15")
                current = 15
            if current < 16:
                invoice_columns = {row[1] for row in conn.execute("PRAGMA table_info(sales_invoices)").fetchall()}
                broker_columns = (
                    ("broker_party_id", "TEXT NOT NULL DEFAULT ''"),
                    ("broker_name_snapshot", "TEXT NOT NULL DEFAULT ''"),
                    ("broker_rate_percent", "TEXT NOT NULL DEFAULT ''"),
                    ("broker_basis_minor", "INTEGER NOT NULL DEFAULT 0"),
                    ("broker_commission_minor", "INTEGER NOT NULL DEFAULT 0"),
                )
                for column_name, declaration in broker_columns:
                    if column_name not in invoice_columns:
                        conn.execute("ALTER TABLE sales_invoices ADD COLUMN {} {}".format(column_name, declaration))
                conn.execute("CREATE INDEX IF NOT EXISTS ix_sales_invoice_broker ON sales_invoices(broker_party_id,status,gregorian_date)")
                conn.execute("""CREATE TABLE IF NOT EXISTS sales_broker_profiles(
                    party_id TEXT PRIMARY KEY,
                    default_rate_percent TEXT NOT NULL DEFAULT '0',
                    is_active INTEGER NOT NULL DEFAULT 1 CHECK(is_active IN (0,1)),
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    created_by_user_id TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    updated_by_user_id TEXT NOT NULL
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_sales_broker_profiles_active ON sales_broker_profiles(is_active,updated_at)")
                conn.execute("""CREATE TABLE IF NOT EXISTS sales_broker_profile_audit(
                    id TEXT PRIMARY KEY, party_id TEXT NOT NULL, event_type TEXT NOT NULL,
                    before_json TEXT NOT NULL DEFAULT '{}', after_json TEXT NOT NULL DEFAULT '{}',
                    occurred_at TEXT NOT NULL, actor_user_id TEXT NOT NULL
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_sales_broker_profile_audit_party ON sales_broker_profile_audit(party_id,occurred_at)")
                conn.execute("CREATE TRIGGER IF NOT EXISTS trg_sales_broker_profile_audit_no_update BEFORE UPDATE ON sales_broker_profile_audit BEGIN SELECT RAISE(ABORT,'broker profile audit is immutable'); END")
                conn.execute("CREATE TRIGGER IF NOT EXISTS trg_sales_broker_profile_audit_no_delete BEFORE DELETE ON sales_broker_profile_audit BEGIN SELECT RAISE(ABORT,'broker profile audit is immutable'); END")
                conn.execute("""CREATE TABLE IF NOT EXISTS sales_broker_commission_entries(
                    id TEXT PRIMARY KEY,
                    invoice_id TEXT NOT NULL,
                    confirmation_sequence INTEGER NOT NULL CHECK(confirmation_sequence >= 1),
                    invoice_no_snapshot TEXT NOT NULL,
                    invoice_date TEXT NOT NULL,
                    party_id TEXT NOT NULL,
                    party_name_snapshot TEXT NOT NULL,
                    basis_minor INTEGER NOT NULL CHECK(basis_minor >= 0),
                    rate_percent TEXT NOT NULL,
                    commission_amount_minor INTEGER NOT NULL CHECK(commission_amount_minor >= 0),
                    currency_code TEXT NOT NULL CHECK(currency_code IN ('IRR','IRT')),
                    created_at TEXT NOT NULL,
                    actor_user_id TEXT NOT NULL,
                    UNIQUE(invoice_id,confirmation_sequence),
                    FOREIGN KEY(invoice_id) REFERENCES sales_invoices(id) ON DELETE RESTRICT
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_sales_broker_commission_party_date ON sales_broker_commission_entries(party_id,invoice_date,created_at)")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_sales_broker_commission_invoice ON sales_broker_commission_entries(invoice_id,confirmation_sequence)")
                conn.execute("CREATE TRIGGER IF NOT EXISTS trg_sales_broker_commission_no_update BEFORE UPDATE ON sales_broker_commission_entries BEGIN SELECT RAISE(ABORT,'broker commission entries are immutable'); END")
                conn.execute("CREATE TRIGGER IF NOT EXISTS trg_sales_broker_commission_no_delete BEFORE DELETE ON sales_broker_commission_entries BEGIN SELECT RAISE(ABORT,'broker commission entries are immutable'); END")
                conn.execute("""CREATE TABLE IF NOT EXISTS sales_broker_commission_adjustments(
                    id TEXT PRIMARY KEY,
                    entry_id TEXT NOT NULL,
                    invoice_id TEXT NOT NULL,
                    adjustment_type TEXT NOT NULL CHECK(adjustment_type IN ('sales_return','invoice_revision','invoice_deleted')),
                    reference_id TEXT NOT NULL,
                    reference_doc_no_snapshot TEXT NOT NULL DEFAULT '',
                    basis_minor INTEGER NOT NULL DEFAULT 0 CHECK(basis_minor >= 0),
                    reversal_minor INTEGER NOT NULL CHECK(reversal_minor >= 0),
                    reason TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    actor_user_id TEXT NOT NULL,
                    UNIQUE(entry_id,adjustment_type,reference_id),
                    FOREIGN KEY(entry_id) REFERENCES sales_broker_commission_entries(id) ON DELETE RESTRICT,
                    FOREIGN KEY(invoice_id) REFERENCES sales_invoices(id) ON DELETE RESTRICT
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_sales_broker_adjustments_entry ON sales_broker_commission_adjustments(entry_id,created_at)")
                conn.execute("CREATE TRIGGER IF NOT EXISTS trg_sales_broker_adjustments_no_update BEFORE UPDATE ON sales_broker_commission_adjustments BEGIN SELECT RAISE(ABORT,'broker commission adjustments are immutable'); END")
                conn.execute("CREATE TRIGGER IF NOT EXISTS trg_sales_broker_adjustments_no_delete BEFORE DELETE ON sales_broker_commission_adjustments BEGIN SELECT RAISE(ABORT,'broker commission adjustments are immutable'); END")
                conn.execute("""CREATE TABLE IF NOT EXISTS sales_broker_accounting_outbox(
                    id TEXT PRIMARY KEY,
                    entry_id TEXT NOT NULL,
                    adjustment_id TEXT,
                    event_type TEXT NOT NULL CHECK(event_type IN ('accrual','reversal')),
                    source_id TEXT NOT NULL,
                    party_id TEXT NOT NULL,
                    party_name_snapshot TEXT NOT NULL,
                    amount_delta_minor INTEGER NOT NULL CHECK(amount_delta_minor <> 0),
                    currency_code TEXT NOT NULL CHECK(currency_code IN ('IRR','IRT')),
                    jalali_date TEXT NOT NULL,
                    gregorian_date TEXT NOT NULL,
                    description TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL DEFAULT 'در انتظار ثبت' CHECK(status IN ('در انتظار ثبت','ثبت‌شده','خطا')),
                    attempts INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT NOT NULL DEFAULT '',
                    journal_id TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    posted_at TEXT,
                    FOREIGN KEY(entry_id) REFERENCES sales_broker_commission_entries(id) ON DELETE RESTRICT,
                    FOREIGN KEY(adjustment_id) REFERENCES sales_broker_commission_adjustments(id) ON DELETE RESTRICT
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_sales_broker_outbox_status ON sales_broker_accounting_outbox(status,created_at)")
                conn.execute("CREATE TRIGGER IF NOT EXISTS trg_sales_broker_outbox_no_delete BEFORE DELETE ON sales_broker_accounting_outbox BEGIN SELECT RAISE(ABORT,'broker accounting outbox is immutable'); END")
                conn.execute("""CREATE TABLE IF NOT EXISTS sales_broker_payments(
                    id TEXT PRIMARY KEY,
                    party_id TEXT NOT NULL,
                    party_name_snapshot TEXT NOT NULL,
                    amount_minor INTEGER NOT NULL CHECK(amount_minor > 0),
                    currency_code TEXT NOT NULL CHECK(currency_code IN ('IRR','IRT')),
                    jalali_date TEXT NOT NULL,
                    gregorian_date TEXT NOT NULL,
                    financial_account_id TEXT NOT NULL,
                    method_code TEXT NOT NULL CHECK(method_code IN ('cash','bank_transfer','card_terminal','other')),
                    reference_no TEXT NOT NULL DEFAULT '',
                    description TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    cash_transaction_id TEXT NOT NULL DEFAULT '',
                    transaction_no_snapshot TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'در انتظار ثبت' CHECK(status IN ('در انتظار ثبت','ثبت‌شده','خطا')),
                    last_error TEXT NOT NULL DEFAULT '',
                    request_payload_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    created_by_user_id TEXT NOT NULL,
                    posted_at TEXT
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_sales_broker_payments_party_date ON sales_broker_payments(party_id,gregorian_date,created_at)")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_sales_broker_payments_status ON sales_broker_payments(status,created_at)")
                conn.execute("""CREATE TABLE IF NOT EXISTS sales_broker_payment_allocations(
                    id TEXT PRIMARY KEY,
                    payment_id TEXT NOT NULL,
                    commission_entry_id TEXT NOT NULL,
                    amount_minor INTEGER NOT NULL CHECK(amount_minor > 0),
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(payment_id) REFERENCES sales_broker_payments(id) ON DELETE RESTRICT,
                    FOREIGN KEY(commission_entry_id) REFERENCES sales_broker_commission_entries(id) ON DELETE RESTRICT,
                    UNIQUE(payment_id,commission_entry_id)
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_sales_broker_payment_allocations_entry ON sales_broker_payment_allocations(commission_entry_id,payment_id)")
                conn.execute("CREATE TRIGGER IF NOT EXISTS trg_sales_broker_payments_no_delete BEFORE DELETE ON sales_broker_payments BEGIN SELECT RAISE(ABORT,'broker payments are retained for audit'); END")
                conn.execute("CREATE TRIGGER IF NOT EXISTS trg_sales_broker_payment_allocations_no_update BEFORE UPDATE ON sales_broker_payment_allocations BEGIN SELECT RAISE(ABORT,'broker payment allocations are immutable'); END")
                conn.execute("CREATE TRIGGER IF NOT EXISTS trg_sales_broker_payment_allocations_no_delete BEFORE DELETE ON sales_broker_payment_allocations BEGIN SELECT RAISE(ABORT,'broker payment allocations are immutable'); END")
                conn.execute("INSERT OR IGNORE INTO sales_schema_migrations(version,applied_at,description) VALUES(16,?,?)",
                             (now_text, "دفتر مستقل و قابل‌ردیابی پورسانت واسطه، اصلاحیه‌ها، همگام‌سازی دفترکل و تسویه"))
                conn.execute("PRAGMA user_version=16")
                current = 16
            if current < 17:
                allocation_columns = {row[1] for row in conn.execute("PRAGMA table_info(sales_broker_payment_allocations)").fetchall()}
                if "created_by_user_id" not in allocation_columns:
                    conn.execute("ALTER TABLE sales_broker_payment_allocations ADD COLUMN created_by_user_id TEXT NOT NULL DEFAULT 'system:migration'")
                conn.execute("""CREATE TABLE IF NOT EXISTS sales_broker_bale_notification_outbox(
                    id TEXT PRIMARY KEY,
                    party_id TEXT NOT NULL,
                    party_name_snapshot TEXT NOT NULL,
                    event_type TEXT NOT NULL CHECK(event_type IN ('commission_created','commission_adjusted','payment_posted','statement_issued')),
                    source_id TEXT NOT NULL,
                    invoice_no_snapshot TEXT NOT NULL DEFAULT '',
                    amount_minor INTEGER NOT NULL DEFAULT 0,
                    currency_code TEXT NOT NULL CHECK(currency_code IN ('IRR','IRT')),
                    jalali_date TEXT NOT NULL DEFAULT '',
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    idempotency_key TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL DEFAULT 'در انتظار ارسال' CHECK(status IN ('در انتظار ارسال','در صف بله','خاموش شده','نیازمند بررسی','خطا')),
                    attempts INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL DEFAULT ''
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_sales_broker_bale_outbox_status ON sales_broker_bale_notification_outbox(status,created_at)")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_sales_broker_bale_outbox_party ON sales_broker_bale_notification_outbox(party_id,created_at)")
                conn.execute("CREATE TRIGGER IF NOT EXISTS trg_sales_broker_bale_outbox_no_delete BEFORE DELETE ON sales_broker_bale_notification_outbox BEGIN SELECT RAISE(ABORT,'broker Bale notification outbox is retained for audit'); END")
                conn.execute("INSERT OR IGNORE INTO sales_schema_migrations(version,applied_at,description) VALUES(17,?,?)",
                             (now_text, "افزودن صف پایدار و قابل‌پیگیری اطلاع‌رسانی پورسانت واسطه در بله"))
                conn.execute("PRAGMA user_version=17")
                current = 17
            if current < 18:
                conn.execute("""CREATE TABLE IF NOT EXISTS sales_broker_notification_bot_outbox(
                    id TEXT PRIMARY KEY,
                    party_id TEXT NOT NULL,
                    party_name_snapshot TEXT NOT NULL,
                    event_type TEXT NOT NULL CHECK(event_type IN ('commission_created','commission_adjusted','payment_posted','statement_issued')),
                    source_id TEXT NOT NULL,
                    invoice_no_snapshot TEXT NOT NULL DEFAULT '',
                    amount_minor INTEGER NOT NULL DEFAULT 0,
                    currency_code TEXT NOT NULL CHECK(currency_code IN ('IRR','IRT')),
                    jalali_date TEXT NOT NULL DEFAULT '',
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    idempotency_key TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL DEFAULT 'در انتظار ارسال' CHECK(status IN ('در انتظار ارسال','در صف بله','خاموش شده','نیازمند بررسی','خطا')),
                    attempts INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_sales_broker_notification_bot_status ON sales_broker_notification_bot_outbox(status,created_at)")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_sales_broker_notification_bot_party ON sales_broker_notification_bot_outbox(party_id,created_at)")
                conn.execute("CREATE TRIGGER IF NOT EXISTS trg_sales_broker_notification_bot_outbox_no_delete BEFORE DELETE ON sales_broker_notification_bot_outbox BEGIN SELECT RAISE(ABORT,'broker notification-bot outbox is retained for audit'); END")
                conn.execute("INSERT OR IGNORE INTO sales_schema_migrations(version,applied_at,description) VALUES(18,?,?)",
                             (now_text, "افزودن صف مستقل اطلاع‌رسانی محرمانه پورسانت واسطه در ربات اطلاع‌رسانی فاکتورها"))
                conn.execute("PRAGMA user_version=18")
                current = 18
            # Item-level commission overrides. This migration deliberately runs
            # after both the clean Stage527 schema (18) and the short-lived
            # invoice-level Stage528 schema (19), without removing legacy fields.
            if current < 20:
                def _add_columns(table_name, declarations):
                    existing_columns = {row[1] for row in conn.execute(
                        "PRAGMA table_info({})".format(table_name)).fetchall()}
                    for column_name, declaration in declarations:
                        if column_name not in existing_columns:
                            conn.execute("ALTER TABLE {} ADD COLUMN {} {}".format(
                                table_name, column_name, declaration))
                _add_columns("sales_invoice_lines", (
                    ("owner_commission_rate_percent", "TEXT NOT NULL DEFAULT ''"),
                    ("broker_rate_percent", "TEXT NOT NULL DEFAULT ''"),
                ))
                _add_columns("sales_commission_entries", (
                    ("contract_commission_mode_snapshot", "TEXT NOT NULL DEFAULT ''"),
                    ("contract_commission_value_snapshot", "TEXT NOT NULL DEFAULT ''"),
                    ("invoice_override_rate_percent", "TEXT NOT NULL DEFAULT ''"),
                ))
                _add_columns("sales_broker_commission_entries", (
                    ("invoice_line_id", "TEXT NOT NULL DEFAULT ''"),
                    ("invoice_line_no_snapshot", "INTEGER NOT NULL DEFAULT 0"),
                    ("product_name_snapshot", "TEXT NOT NULL DEFAULT ''"),
                ))
                _add_columns("sales_invoices", (
                    ("broker_commission_detail_version", "INTEGER NOT NULL DEFAULT 0"),
                ))
                conn.execute("CREATE INDEX IF NOT EXISTS ix_sales_broker_commission_line ON sales_broker_commission_entries(invoice_line_id,invoice_id)")
                conn.execute("INSERT OR IGNORE INTO sales_schema_migrations(version,applied_at,description) VALUES(20,?,?)",
                             (now_text, "ثبت مستقل نرخ حق‌العمل و پورسانت واسطه در سطح هر ردیف فاکتور فروش"))
                conn.execute("PRAGMA user_version=20")
                current = 20

    def close(self):
        self.connection.close()


class SalesService(object):
    def __init__(self, database, party_service, catalog_service, inventory_service,
                 numbering_service, financial_setup_service):
        self.database = database
        self.party_service = party_service
        self.catalog_service = catalog_service
        self.inventory_service = inventory_service
        self.numbering_service = numbering_service
        self.financial_setup_service = financial_setup_service
        self.accounting_service = None
        self.consignment_service = None

    # ------------------------------------------------------------------
    # Confidential broker commission service.  Operational entries live in
    # the sales ledger; accounting entries are posted through an idempotent
    # durable outbox because sales and accounting use separate SQLite files.
    # ------------------------------------------------------------------
    @staticmethod
    def _broker_rate(value, label="نرخ پورسانت"):
        try:
            rate = Decimal(to_standard_decimal_text(str(value if value is not None else "0").strip() or "0"))
        except (InvalidOperation, TypeError, ValueError):
            raise SalesValidationError("{} معتبر نیست.".format(label))
        if not rate.is_finite() or rate < 0 or rate > 100:
            raise SalesValidationError("{} باید بین صفر تا ۱۰۰ درصد باشد.".format(label))
        if max(0, -rate.as_tuple().exponent) > 6:
            raise SalesValidationError("{} حداکثر می‌تواند شش رقم اعشار داشته باشد.".format(label))
        return rate.normalize() if rate else Decimal("0")

    @staticmethod
    def calculate_broker_commission_minor(basis_minor, rate_percent):
        basis = int(basis_minor or 0)
        rate = SalesService._broker_rate(rate_percent)
        if basis < 0:
            raise SalesValidationError("مبلغ مبنای پورسانت نمی‌تواند منفی باشد.")
        return int((Decimal(basis) * rate / Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))

    def _broker_bale_notifications_enabled(self, event_type):
        """Return the manager-controlled preference for a broker notice.

        Preferences default to enabled for the events explicitly requested for this
        feature, but the delivery runtime still enforces customer-club entitlement,
        bot settings, and exact verified party-to-chat matching.
        """
        import os
        path = os.path.join(os.path.dirname(os.path.abspath(self.database.path)),
                            "ui_preferences", "broker_bale_notifications.json")
        try:
            with open(path, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
            events = payload.get("events", {}) if isinstance(payload, dict) else {}
            return bool(events.get(event_type, True))
        except (OSError, ValueError, TypeError):
            return True

    def _queue_broker_bale_notice(self, conn, party_id, party_name, event_type, source_id,
                                  invoice_no="", amount_minor=0, currency_code="IRT",
                                  jalali_date="", payload=None):
        if not party_id or not self._broker_bale_notifications_enabled(event_type):
            return ""
        allowed = {"commission_created", "commission_adjusted", "payment_posted", "statement_issued"}
        if event_type not in allowed:
            return ""
        stable_source = str(source_id or "").strip()
        if not stable_source:
            return ""
        key = "broker-bale:{}:{}".format(event_type, stable_source)
        existing = conn.execute("SELECT id FROM sales_broker_bale_notification_outbox WHERE idempotency_key=?", (key,)).fetchone()
        if existing:
            return str(existing[0])
        now = _now()
        event_id = _id()
        safe_payload = dict(payload or {})
        safe_payload.update({"party_id": str(party_id), "party_name": str(party_name or ""),
                             "invoice_no": str(invoice_no or ""), "amount_minor": int(amount_minor or 0),
                             "currency_code": str(currency_code or "IRT"), "jalali_date": str(jalali_date or "")})
        conn.execute("""INSERT INTO sales_broker_bale_notification_outbox(
            id,party_id,party_name_snapshot,event_type,source_id,invoice_no_snapshot,amount_minor,
            currency_code,jalali_date,payload_json,idempotency_key,status,attempts,last_error,created_at,updated_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,'در انتظار ارسال',0,'',?,?)""",
            (event_id, str(party_id), str(party_name or ""), event_type, stable_source,
             str(invoice_no or ""), int(amount_minor or 0), str(currency_code or "IRT"),
             str(jalali_date or ""), json.dumps(safe_payload, ensure_ascii=False, sort_keys=True),
             key, now, now))
        return event_id

    def _broker_notification_bot_enabled(self, event_type):
        """Independent per-event preference for the invoice-notification bot."""
        import os
        path = os.path.join(os.path.dirname(os.path.abspath(self.database.path)),
                            "ui_preferences", "broker_notification_bot_notifications.json")
        try:
            with open(path, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
            events = payload.get("events", {}) if isinstance(payload, dict) else {}
            return bool(events.get(event_type, True))
        except (OSError, ValueError, TypeError):
            return True

    def _queue_broker_notification_bot_notice(self, conn, party_id, party_name, event_type, source_id,
                                             invoice_no="", amount_minor=0, currency_code="IRT",
                                             jalali_date="", payload=None):
        """Queue to the independent invoice/operations bot, without using club-bot state."""
        if not party_id or not self._broker_notification_bot_enabled(event_type):
            return ""
        allowed = {"commission_created", "commission_adjusted", "payment_posted", "statement_issued"}
        if event_type not in allowed:
            return ""
        stable_source = str(source_id or "").strip()
        if not stable_source:
            return ""
        key = "broker-notification-bot:{}:{}".format(event_type, stable_source)
        existing = conn.execute("SELECT id FROM sales_broker_notification_bot_outbox WHERE idempotency_key=?", (key,)).fetchone()
        if existing:
            return str(existing[0])
        now = _now()
        event_id = _id()
        safe_payload = dict(payload or {})
        safe_payload.update({"party_id": str(party_id), "party_name": str(party_name or ""),
                             "invoice_no": str(invoice_no or ""), "amount_minor": int(amount_minor or 0),
                             "currency_code": str(currency_code or "IRT"), "jalali_date": str(jalali_date or "")})
        conn.execute("""INSERT INTO sales_broker_notification_bot_outbox(
            id,party_id,party_name_snapshot,event_type,source_id,invoice_no_snapshot,amount_minor,
            currency_code,jalali_date,payload_json,idempotency_key,status,attempts,last_error,created_at,updated_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,'در انتظار ارسال',0,'',?,?)""",
            (event_id, str(party_id), str(party_name or ""), event_type, stable_source,
             str(invoice_no or ""), int(amount_minor or 0), str(currency_code or "IRT"),
             str(jalali_date or ""), json.dumps(safe_payload, ensure_ascii=False, sort_keys=True),
             key, now, now))
        return event_id

    def queue_broker_statement_notice(self, party_id, statement_key, amount_minor, currency_code,
                                      jalali_date, actor_user_id=""):
        profile = self.database.connection.execute(
            "SELECT party_name_snapshot FROM sales_broker_commission_entries WHERE party_id=? ORDER BY created_at DESC LIMIT 1",
            (str(party_id),)).fetchone()
        party = self.party_service.get_party(str(party_id)) if self.party_service else None
        if not party:
            raise SalesValidationError("پروندهٔ واسطه برای اطلاع‌رسانی صورت‌حساب پیدا نشد.")
        with self.database.transaction() as conn:
            party_name = str(party.get("display_name") or (profile[0] if profile else ""))
            club_event = self._queue_broker_bale_notice(
                conn, str(party_id), party_name, "statement_issued", str(statement_key), "",
                int(amount_minor or 0), currency_code, jalali_date,
                {"actor_user_id": str(actor_user_id or "")})
            notification_event = self._queue_broker_notification_bot_notice(
                conn, str(party_id), party_name, "statement_issued", str(statement_key), "",
                int(amount_minor or 0), currency_code, jalali_date,
                {"actor_user_id": str(actor_user_id or "")})
            return {"customer_club": club_event, "notification_bot": notification_event}

    def list_broker_bale_notifications(self, party_id="", limit=200):
        query = "SELECT * FROM sales_broker_bale_notification_outbox"
        params = []
        if party_id:
            query += " WHERE party_id=?"
            params.append(str(party_id))
        query += " ORDER BY created_at DESC,id DESC LIMIT ?"
        params.append(max(1, min(2000, int(limit or 200))))
        return [dict(row) for row in self.database.connection.execute(query, tuple(params)).fetchall()]

    def list_broker_profiles(self, include_inactive=False, search=""):
        clauses, params = [], []
        if not include_inactive:
            clauses.append("p.is_active=1")
        if str(search or "").strip():
            # Search on the party registry below to avoid duplicating its Persian search policy.
            pass
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        rows = self.database.connection.execute(
            "SELECT p.* FROM sales_broker_profiles p" + where + " ORDER BY p.is_active DESC,p.updated_at DESC,p.party_id",
            params,
        ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            party = self.party_service.get_party(str(item.get("party_id") or "")) if self.party_service else None
            if not party:
                continue
            item.update({"party_name": str(party.get("display_name") or ""),
                         "party_code": str(party.get("custom_code") or ""),
                         "party_is_active": bool(party.get("is_active")),
                         "party_roles": tuple(party.get("roles") or ())})
            if search and not search_matches(search, item["party_name"], item["party_code"]):
                continue
            result.append(item)
        return result

    def save_broker_profile(self, party_id, default_rate_percent, actor_user_id, notes="", is_active=True):
        party_id = str(party_id or "").strip()
        party = self.party_service.get_party(party_id) if self.party_service and party_id else None
        if not party or not party.get("is_active") or "broker" not in tuple(party.get("roles") or ()):
            raise SalesValidationError("برای تعریف واسطه، یک شخص فعال با نقش «واسطه‌گر» از پروندهٔ اشخاص انتخاب کنید.")
        rate = self._broker_rate(default_rate_percent)
        notes = normalize_persian_display(notes or "").strip()
        if len(notes) > 2000:
            raise SalesValidationError("یادداشت واسطه بیش از حد مجاز طولانی است.")
        now = _now()
        with self.database.transaction() as conn:
            old = conn.execute("SELECT * FROM sales_broker_profiles WHERE party_id=?", (party_id,)).fetchone()
            before = dict(old) if old else {}
            after = {"party_id": party_id, "default_rate_percent": format(rate, "f"),
                     "is_active": 1 if is_active else 0, "notes": notes}
            if old:
                conn.execute("""UPDATE sales_broker_profiles SET default_rate_percent=?,is_active=?,notes=?,
                    updated_at=?,updated_by_user_id=? WHERE party_id=?""",
                    (after["default_rate_percent"], after["is_active"], notes, now, str(actor_user_id), party_id))
                event_type = "ویرایش پرونده واسطه"
            else:
                conn.execute("""INSERT INTO sales_broker_profiles(
                    party_id,default_rate_percent,is_active,notes,created_at,created_by_user_id,updated_at,updated_by_user_id
                ) VALUES(?,?,?,?,?,?,?,?)""",
                    (party_id, after["default_rate_percent"], after["is_active"], notes,
                     now, str(actor_user_id), now, str(actor_user_id)))
                event_type = "ایجاد پرونده واسطه"
            conn.execute("""INSERT INTO sales_broker_profile_audit(
                id,party_id,event_type,before_json,after_json,occurred_at,actor_user_id
            ) VALUES(?,?,?,?,?,?,?)""",
                (_id(), party_id, event_type, json.dumps(before, ensure_ascii=False, sort_keys=True),
                 json.dumps(after, ensure_ascii=False, sort_keys=True), now, str(actor_user_id)))
        return next((row for row in self.list_broker_profiles(include_inactive=True)
                     if str(row.get("party_id")) == party_id), None)

    def set_broker_profile_active(self, party_id, is_active, actor_user_id):
        party_id = str(party_id or "").strip()
        now = _now()
        with self.database.transaction() as conn:
            row = conn.execute("SELECT * FROM sales_broker_profiles WHERE party_id=?", (party_id,)).fetchone()
            if not row:
                raise SalesValidationError("پروندهٔ واسطه پیدا نشد.")
            before = dict(row)
            active = 1 if is_active else 0
            if int(row["is_active"]) == active:
                return dict(row)
            conn.execute("UPDATE sales_broker_profiles SET is_active=?,updated_at=?,updated_by_user_id=? WHERE party_id=?",
                         (active, now, str(actor_user_id), party_id))
            after = dict(before, is_active=active, updated_at=now, updated_by_user_id=str(actor_user_id))
            conn.execute("""INSERT INTO sales_broker_profile_audit(
                id,party_id,event_type,before_json,after_json,occurred_at,actor_user_id
            ) VALUES(?,?,?,?,?,?,?)""",
                (_id(), party_id, "فعال‌سازی پرونده واسطه" if active else "غیرفعال‌سازی پرونده واسطه",
                 json.dumps(before, ensure_ascii=False, sort_keys=True), json.dumps(after, ensure_ascii=False, sort_keys=True),
                 now, str(actor_user_id)))
        return next((row for row in self.list_broker_profiles(include_inactive=True)
                     if str(row.get("party_id")) == party_id), None)

    def _prepare_broker_terms(self, payload, totals, actor_user_id, existing_broker_id="", lines=None):
        """Validate the broker identity/default rate; compute draft total per line."""
        data = dict(payload or {})
        party_id = str(data.get("broker_party_id") or "").strip()
        lines = list(lines or ())
        if not party_id:
            if str(data.get("broker_rate_percent") or "").strip() or any(
                    str(line.get("broker_rate_percent") or "").strip() for line in lines):
                raise SalesValidationError("برای تعیین پورسانت ردیفی، ابتدا واسطه‌گر فاکتور را انتخاب کنید.")
            return {"broker_party_id": "", "broker_name_snapshot": "", "broker_rate_percent": "",
                    "broker_basis_minor": 0, "broker_commission_minor": 0}
        profile = self.database.connection.execute(
            "SELECT * FROM sales_broker_profiles WHERE party_id=?", (party_id,)).fetchone()
        if not profile:
            raise SalesValidationError("واسطهٔ انتخاب‌شده پروندهٔ فعال در بخش مدیریت واسطه‌گر ندارد.")
        if not int(profile["is_active"] or 0) and party_id != str(existing_broker_id or ""):
            raise SalesValidationError("واسطهٔ انتخاب‌شده غیرفعال است؛ برای فاکتور جدید واسطهٔ فعال انتخاب کنید.")
        party = self.party_service.get_party(party_id) if self.party_service else None
        if not party or not party.get("is_active") or "broker" not in tuple(party.get("roles") or ()):
            raise SalesValidationError("پروندهٔ شخص واسطه فعال نیست یا نقش واسطه‌گر ندارد.")
        raw_default_rate = data.get("broker_rate_percent")
        rate = self._broker_rate(
            raw_default_rate if str(raw_default_rate or "").strip() else profile["default_rate_percent"])
        basis_total = 0
        amount_total = 0
        for index, total_line in enumerate(totals.get("lines") or ()):
            line = lines[index] if index < len(lines) else {}
            basis = max(0, int(total_line.get("net_tax_basis_minor") or 0))
            raw_line_rate = line.get("broker_rate_percent")
            line_rate = self._broker_rate(raw_line_rate if str(raw_line_rate or "").strip() else rate)
            basis_total += basis
            amount_total += self.calculate_broker_commission_minor(basis, line_rate)
        return {"broker_party_id": party_id,
                "broker_name_snapshot": str(party.get("display_name") or ""),
                # Header rate is a fallback for rows left blank, never an invoice-wide override.
                "broker_rate_percent": format(rate, "f"),
                "broker_basis_minor": int(basis_total), "broker_commission_minor": int(amount_total)}

    def _queue_broker_accounting_event(self, conn, entry, amount_delta_minor, actor_user_id,
                                       event_type="accrual", adjustment_id=None, description=""):
        amount = int(amount_delta_minor or 0)
        if amount == 0:
            return ""
        stable_ref = str(adjustment_id or entry.get("id") or "")
        key = "broker-{}:{}".format("accrual" if event_type == "accrual" else "reversal", stable_ref)
        existing = conn.execute("SELECT id FROM sales_broker_accounting_outbox WHERE idempotency_key=?", (key,)).fetchone()
        if existing:
            return str(existing[0])
        now = _now()
        event_id = _id()
        invoice_context = conn.execute("SELECT jalali_date,gregorian_date FROM sales_invoices WHERE id=?",
                                       (str(entry.get("invoice_id") or ""),)).fetchone()
        invoice_no = str(entry.get("invoice_no_snapshot") or "")
        jalali_date = str(entry.get("jalali_date") or ((invoice_context["jalali_date"] if invoice_context else "")) or "")
        gregorian_date = str(entry.get("gregorian_date") or ((invoice_context["gregorian_date"] if invoice_context else "")) or date.today().isoformat())
        desc = description or ("ثبت پورسانت واسطه بابت فاکتور {}".format(invoice_no)
                               if event_type == "accrual" else
                               "اصلاح پورسانت واسطه بابت فاکتور {}".format(invoice_no))
        conn.execute("""INSERT INTO sales_broker_accounting_outbox(
            id,entry_id,adjustment_id,event_type,source_id,party_id,party_name_snapshot,amount_delta_minor,
            currency_code,jalali_date,gregorian_date,description,idempotency_key,status,attempts,last_error,
            journal_id,created_at,posted_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,'در انتظار ثبت',0,'','',?,NULL)""",
            (event_id, str(entry.get("id") or ""), str(adjustment_id) if adjustment_id else None,
             event_type, stable_ref, str(entry.get("party_id") or ""), str(entry.get("party_name_snapshot") or ""),
             amount, str(entry.get("currency_code") or "IRT"), jalali_date,
             gregorian_date, desc, key, now))
        return event_id

    def _create_broker_accrual(self, conn, invoice_row, lines, actor_user_id, now):
        """Create one immutable broker commission entry per sales invoice line."""
        party_id = str(invoice_row["broker_party_id"] or "").strip()
        basis_total = 0
        amount_total = 0
        created = []
        default_rate = self._broker_rate(invoice_row["broker_rate_percent"] or "0")
        sequence = int(conn.execute(
            "SELECT COALESCE(MAX(confirmation_sequence),0)+1 FROM sales_broker_commission_entries WHERE invoice_id=?",
            (str(invoice_row["id"]),)).fetchone()[0])
        for line in lines:
            line_basis = max(0, int(line["net_tax_basis_minor"] or 0))
            basis_total += line_basis
            raw_rate = line["broker_rate_percent"] if "broker_rate_percent" in line.keys() else ""
            rate = self._broker_rate(raw_rate if str(raw_rate or "").strip() else default_rate)
            line_amount = self.calculate_broker_commission_minor(line_basis, rate) if party_id else 0
            amount_total += line_amount
            if not party_id:
                continue
            entry_id = _id()
            entry = {"id": entry_id, "invoice_id": str(invoice_row["id"]),
                     "invoice_no_snapshot": str(invoice_row["document_no"] or ""),
                     "invoice_date": str(invoice_row["gregorian_date"] or date.today().isoformat()),
                     "jalali_date": str(invoice_row["jalali_date"] or ""),
                     "gregorian_date": str(invoice_row["gregorian_date"] or date.today().isoformat()),
                     "party_id": party_id, "party_name_snapshot": str(invoice_row["broker_name_snapshot"] or ""),
                     "invoice_line_id": str(line["id"]),
                     "invoice_line_no_snapshot": int(line["line_no"] or 0),
                     "product_name_snapshot": str(line["product_name_snapshot"] or ""),
                     "basis_minor": line_basis, "rate_percent": format(rate, "f"),
                     "commission_amount_minor": line_amount,
                     "currency_code": str(invoice_row["base_currency"] or "IRT")}
            conn.execute("""INSERT INTO sales_broker_commission_entries(
                id,invoice_id,confirmation_sequence,invoice_no_snapshot,invoice_date,party_id,party_name_snapshot,
                basis_minor,rate_percent,commission_amount_minor,currency_code,created_at,actor_user_id,
                invoice_line_id,invoice_line_no_snapshot,product_name_snapshot
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (entry_id, entry["invoice_id"], sequence, entry["invoice_no_snapshot"], entry["invoice_date"],
                 party_id, entry["party_name_snapshot"], line_basis, entry["rate_percent"], line_amount,
                 entry["currency_code"], now, str(actor_user_id), entry["invoice_line_id"],
                 entry["invoice_line_no_snapshot"], entry["product_name_snapshot"]))
            sequence += 1
            if line_amount > 0:
                self._queue_broker_accounting_event(
                    conn, entry, line_amount, actor_user_id, "accrual",
                    description="پورسانت واسطه بابت {} در فاکتور {}".format(
                        entry["product_name_snapshot"] or "کالا", entry["invoice_no_snapshot"]))
                notice_payload = {"rate_percent": entry["rate_percent"], "basis_minor": line_basis,
                                  "product_name": entry["product_name_snapshot"],
                                  "invoice_line_no": entry["invoice_line_no_snapshot"]}
                self._queue_broker_bale_notice(conn, party_id, entry["party_name_snapshot"], "commission_created",
                                               entry_id, entry["invoice_no_snapshot"], line_amount,
                                               entry["currency_code"], entry["jalali_date"], notice_payload)
                self._queue_broker_notification_bot_notice(
                    conn, party_id, entry["party_name_snapshot"], "commission_created", entry_id,
                    entry["invoice_no_snapshot"], line_amount, entry["currency_code"],
                    entry["jalali_date"], notice_payload)
            created.append(entry)
        conn.execute("""UPDATE sales_invoices SET broker_basis_minor=?,broker_commission_minor=?,
            broker_commission_detail_version=1 WHERE id=?""",
            (basis_total if party_id else 0, amount_total if party_id else 0, str(invoice_row["id"])))
        return created

    def _create_broker_adjustment(self, conn, entry, adjustment_type, reference_id, reference_doc_no,
                                  basis_minor, reversal_minor, reason, actor_user_id, now):
        existing = conn.execute("""SELECT * FROM sales_broker_commission_adjustments
            WHERE entry_id=? AND adjustment_type=? AND reference_id=?""",
            (str(entry["id"]), str(adjustment_type), str(reference_id))).fetchone()
        if existing:
            return dict(existing)
        adjustment_id = _id()
        conn.execute("""INSERT INTO sales_broker_commission_adjustments(
            id,entry_id,invoice_id,adjustment_type,reference_id,reference_doc_no_snapshot,basis_minor,
            reversal_minor,reason,created_at,actor_user_id
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (adjustment_id, str(entry["id"]), str(entry["invoice_id"]), str(adjustment_type), str(reference_id),
             str(reference_doc_no or ""), max(0, int(basis_minor or 0)), max(0, int(reversal_minor or 0)),
             normalize_persian_display(reason or "").strip(), now, str(actor_user_id)))
        if int(reversal_minor or 0) > 0:
            full_entry = dict(entry)
            full_entry.setdefault("jalali_date", entry.get("invoice_date") or "")
            self._queue_broker_accounting_event(
                conn, full_entry, -int(reversal_minor), actor_user_id, "reversal", adjustment_id,
                "برگشت/اصلاح {} پورسانت واسطه بابت فاکتور {}".format(adjustment_type, entry.get("invoice_no_snapshot") or ""))
            adjustment_payload = {"adjustment_type": str(adjustment_type), "reason": str(reason or "")}
            adjustment_invoice_no = str(entry.get("invoice_no_snapshot") or "")
            adjustment_date = str(entry.get("jalali_date") or entry.get("invoice_date") or "")
            self._queue_broker_bale_notice(
                conn, str(entry.get("party_id") or ""), str(entry.get("party_name_snapshot") or ""),
                "commission_adjusted", adjustment_id, adjustment_invoice_no,
                -int(reversal_minor), str(entry.get("currency_code") or "IRT"), adjustment_date,
                adjustment_payload)
            self._queue_broker_notification_bot_notice(
                conn, str(entry.get("party_id") or ""), str(entry.get("party_name_snapshot") or ""),
                "commission_adjusted", adjustment_id, adjustment_invoice_no,
                -int(reversal_minor), str(entry.get("currency_code") or "IRT"), adjustment_date,
                adjustment_payload)
        return dict(conn.execute("SELECT * FROM sales_broker_commission_adjustments WHERE id=?", (adjustment_id,)).fetchone())

    def _reverse_broker_invoice_entries(self, conn, invoice_id, adjustment_type, reference_id,
                                        reference_doc_no, reason, actor_user_id, now):
        entries = conn.execute("""SELECT * FROM sales_broker_commission_entries WHERE invoice_id=?
            ORDER BY confirmation_sequence DESC""", (str(invoice_id),)).fetchall()
        created = []
        for row in entries:
            entry = dict(row)
            prior = conn.execute("SELECT COALESCE(SUM(reversal_minor),0) FROM sales_broker_commission_adjustments WHERE entry_id=?",
                                 (entry["id"],)).fetchone()
            remaining = max(0, int(entry["commission_amount_minor"] or 0) - int(prior[0] or 0))
            if remaining <= 0:
                continue
            created.append(self._create_broker_adjustment(
                conn, entry, adjustment_type, reference_id, reference_doc_no,
                int(entry["basis_minor"] or 0), remaining, reason, actor_user_id, now))
        return created

    def _adjust_broker_for_return(self, conn, invoice_id, return_id, return_no, basis_minor,
                                  reason, actor_user_id, now, line_bases=None,
                                  amount_scale=Decimal("1"), line_amount_scales=None):
        """Reverse broker commission by returned invoice line; retain legacy invoice fallback."""
        line_bases = {str(key): max(0, int(value or 0)) for key, value in (line_bases or {}).items()}
        line_amount_scales = {str(key): Decimal(str(value or "1"))
                              for key, value in (line_amount_scales or {}).items()}
        rows = conn.execute("""SELECT * FROM sales_broker_commission_entries WHERE invoice_id=?
            ORDER BY confirmation_sequence DESC""", (str(invoice_id),)).fetchall()
        entries = []
        has_line_entries = any(str(row["invoice_line_id"] or "").strip() for row in rows)
        for row in rows:
            item = dict(row)
            line_id = str(item.get("invoice_line_id") or "").strip()
            if has_line_entries and line_id:
                returned_basis = line_bases.get(line_id, 0)
            elif has_line_entries:
                # Do not let a legacy aggregate row double-count an invoice that
                # already has item-level commission entries.
                continue
            else:
                returned_basis = max(0, int(basis_minor or 0))
            if returned_basis <= 0:
                continue
            adjustments = conn.execute("SELECT adjustment_type,basis_minor,reversal_minor FROM sales_broker_commission_adjustments WHERE entry_id=?",
                                      (item["id"],)).fetchall()
            full_reversed = sum(int(a["reversal_minor"] or 0) for a in adjustments
                                if str(a["adjustment_type"]) in ("invoice_revision", "invoice_deleted"))
            if full_reversed >= int(item["commission_amount_minor"] or 0):
                continue
            previous_basis = sum(int(a["basis_minor"] or 0) for a in adjustments
                                 if str(a["adjustment_type"]) == "sales_return")
            previous_reversed = sum(int(a["reversal_minor"] or 0) for a in adjustments
                                    if str(a["adjustment_type"]) == "sales_return")
            scale = line_amount_scales.get(line_id, Decimal(str(amount_scale or "1"))) if line_id else Decimal(str(amount_scale or "1"))
            raw_basis = int(item["basis_minor"] or 0)
            comparison_basis = max(0, self._round_minor(Decimal(raw_basis) * scale))
            cumulative_basis = min(comparison_basis, previous_basis + returned_basis)
            if comparison_basis > 0 and scale != Decimal("1"):
                # Preserve the actual immutable accrued commission but prorate the
                # reversal against the correctly scaled sale basis. A full returned
                # line must reverse the full original accrual, even if it was itself
                # recorded at the legacy 1000x amount.
                target_reversal = self._round_minor(
                    Decimal(int(item["commission_amount_minor"] or 0)) *
                    Decimal(cumulative_basis) / Decimal(comparison_basis)
                )
            elif cumulative_basis >= raw_basis:
                target_reversal = int(item["commission_amount_minor"] or 0)
            else:
                target_reversal = self.calculate_broker_commission_minor(cumulative_basis, item["rate_percent"])
            target_reversal = min(int(item["commission_amount_minor"] or 0), max(previous_reversed, target_reversal))
            delta = max(0, target_reversal - previous_reversed)
            if delta > 0:
                entries.append(self._create_broker_adjustment(
                    conn, item, "sales_return", "{}:{}".format(return_id, line_id or "legacy"),
                    return_no, returned_basis, delta, reason, actor_user_id, now))
        return entries

    def sync_broker_accounting_outbox(self, actor_user_id, limit=100):
        """Idempotently post pending broker accrual/reversal events to the shared GL."""
        accounting = getattr(self, "accounting_service", None)
        if accounting is None:
            return {"posted": 0, "failed": [], "pending": int(self.database.connection.execute(
                "SELECT COUNT(*) FROM sales_broker_accounting_outbox WHERE status<>'ثبت‌شده'").fetchone()[0])}
        rows = self.database.connection.execute("""SELECT * FROM sales_broker_accounting_outbox
            WHERE status<>'ثبت‌شده' ORDER BY created_at,id LIMIT ?""", (max(1, int(limit or 100)),)).fetchall()
        posted, failed = 0, []
        for row in rows:
            event = dict(row)
            try:
                # Recover if the journal was committed but the outbox acknowledgement was interrupted.
                existing_journal = accounting.database.connection.execute(
                    "SELECT id FROM accounting_journals WHERE idempotency_key=? LIMIT 1",
                    (str(event["idempotency_key"]),)).fetchone()
                if existing_journal:
                    journal_id = str(existing_journal[0])
                else:
                    amount = int(event["amount_delta_minor"])
                    liability_line = {"account_id": "system-account-2210", "party_id": event["party_id"],
                                      "party_name_snapshot": event["party_name_snapshot"],
                                      "description": "بدهی پورسانت واسطه {}".format(event["party_name_snapshot"])}
                    expense_line = {"account_id": "system-account-5320",
                                    "description": "هزینه پورسانت واسطه {}".format(event["party_name_snapshot"])}
                    if amount > 0:
                        lines = [dict(expense_line, debit_minor=amount), dict(liability_line, credit_minor=amount)]
                    else:
                        lines = [dict(liability_line, debit_minor=-amount), dict(expense_line, credit_minor=-amount)]
                    result = accounting.create_posted_manual_journal({
                        "source_module": "sales", "source_type": "manual_adjustment", "source_id": event["source_id"],
                        "source_document_no_snapshot": event["description"], "jalali_date": event["jalali_date"],
                        "gregorian_date": event["gregorian_date"], "description": event["description"],
                        "currency_code": event["currency_code"], "idempotency_key": event["idempotency_key"],
                        "lines": lines,
                    }, actor_user_id)
                    journal_id = str((result or {}).get("id") or (result or {}).get("journal_id") or "")
                    if not journal_id:
                        found = accounting.database.connection.execute(
                            "SELECT id FROM accounting_journals WHERE idempotency_key=? LIMIT 1",
                            (str(event["idempotency_key"]),)).fetchone()
                        if not found:
                            raise SalesValidationError("سند حسابداری پورسانت ساخته شد، اما شناسهٔ سند برنگشت.")
                        journal_id = str(found[0])
                with self.database.transaction() as conn:
                    conn.execute("""UPDATE sales_broker_accounting_outbox SET status='ثبت‌شده',journal_id=?,
                        posted_at=?,attempts=attempts+1,last_error='' WHERE id=? AND status<>'ثبت‌شده'""",
                        (journal_id, _now(), event["id"]))
                posted += 1
            except Exception as exc:
                error = normalize_persian_display(str(exc) or exc.__class__.__name__)[:500]
                with self.database.transaction() as conn:
                    conn.execute("UPDATE sales_broker_accounting_outbox SET status='خطا',attempts=attempts+1,last_error=? WHERE id=?",
                                 (error, event["id"]))
                failed.append({"event_id": event["id"], "error": error})
        pending = int(self.database.connection.execute(
            "SELECT COUNT(*) FROM sales_broker_accounting_outbox WHERE status<>'ثبت‌شده'").fetchone()[0])
        return {"posted": posted, "failed": failed, "pending": pending}

    def _broker_ledger_rows(self, conn, party_id="", start_date=None, end_date=None):
        clauses, params = [], []
        if party_id:
            clauses.append("e.party_id=?")
            params.append(str(party_id))
        if start_date:
            clauses.append("e.invoice_date>=?")
            params.append(str(start_date))
        if end_date:
            clauses.append("e.invoice_date<=?")
            params.append(str(end_date))
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        entries = conn.execute("SELECT e.* FROM sales_broker_commission_entries e" + where +
                               " ORDER BY e.invoice_date,e.created_at,e.id", params).fetchall()
        result = []
        for row in entries:
            item = dict(row)
            adjustments = conn.execute("SELECT * FROM sales_broker_commission_adjustments WHERE entry_id=? ORDER BY created_at,id",
                                       (item["id"],)).fetchall()
            item["adjustments"] = [dict(a) for a in adjustments]
            item["reversed_minor"] = sum(int(a["reversal_minor"] or 0) for a in adjustments)
            item["earned_minor"] = max(0, int(item["commission_amount_minor"] or 0) - item["reversed_minor"])
            allocations = conn.execute("""SELECT a.amount_minor,p.status FROM sales_broker_payment_allocations a
                JOIN sales_broker_payments p ON p.id=a.payment_id WHERE a.commission_entry_id=?""",
                (item["id"],)).fetchall()
            item["paid_minor"] = sum(int(a["amount_minor"] or 0) for a in allocations if str(a["status"]) == "ثبت‌شده")
            item["reserved_minor"] = sum(int(a["amount_minor"] or 0) for a in allocations
                                          if str(a["status"]) in ("در انتظار ثبت", "خطا"))
            item["balance_minor"] = item["earned_minor"] - item["paid_minor"]
            item["available_minor"] = max(0, item["balance_minor"] - item["reserved_minor"])
            outbox = conn.execute("SELECT status,last_error,journal_id FROM sales_broker_accounting_outbox WHERE entry_id=? ORDER BY created_at,id",
                                  (item["id"],)).fetchall()
            if int(item.get("commission_amount_minor") or 0) <= 0 and not outbox:
                item["accounting_status"] = "بدون مبلغ"
            else:
                item["accounting_status"] = "ثبت‌شده" if outbox and all(str(o["status"]) == "ثبت‌شده" for o in outbox) else (
                    "خطا" if any(str(o["status"]) == "خطا" for o in outbox) else "در انتظار ثبت")
            result.append(item)
        return result

    def get_broker_commission_ledger(self, party_id="", start_date=None, end_date=None, search=""):
        rows = self._broker_ledger_rows(self.database.connection, party_id, start_date, end_date)
        search = str(search or "").strip()
        if search:
            rows = [row for row in rows if search_matches(search, row.get("invoice_no_snapshot"),
                    row.get("party_name_snapshot"), row.get("product_name_snapshot"),
                    row.get("invoice_line_no_snapshot"))]
        return rows

    def get_broker_commission_summary(self, party_id="", start_date=None, end_date=None):
        rows = self.get_broker_commission_ledger(party_id, start_date, end_date)
        return {"accrued_minor": sum(int(r["commission_amount_minor"] or 0) for r in rows),
                "reversed_minor": sum(int(r["reversed_minor"] or 0) for r in rows),
                "earned_minor": sum(int(r["earned_minor"] or 0) for r in rows),
                "paid_minor": sum(int(r["paid_minor"] or 0) for r in rows),
                "reserved_minor": sum(int(r["reserved_minor"] or 0) for r in rows),
                "balance_minor": sum(int(r["balance_minor"] or 0) for r in rows),
                "available_minor": sum(int(r["available_minor"] or 0) for r in rows),
                "count": len(rows)}

    def list_broker_payments(self, party_id="", start_date=None, end_date=None):
        """List broker settlements; optional bounds filter the payment date (Gregorian ISO)."""
        clauses, params = [], []
        if party_id:
            clauses.append("party_id=?")
            params.append(str(party_id))
        if start_date:
            clauses.append("gregorian_date>=?")
            params.append(str(start_date))
        if end_date:
            clauses.append("gregorian_date<=?")
            params.append(str(end_date))
        query = "SELECT * FROM sales_broker_payments"
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY gregorian_date DESC,created_at DESC,id DESC"
        return [dict(row) for row in self.database.connection.execute(query, tuple(params)).fetchall()]

    def _post_broker_payment_record(self, payment_id, actor_user_id):
        row = self.database.connection.execute("SELECT * FROM sales_broker_payments WHERE id=?", (str(payment_id),)).fetchone()
        if not row:
            raise SalesValidationError("درخواست پرداخت پورسانت پیدا نشد.")
        payment = dict(row)
        if payment["status"] == "ثبت‌شده":
            return payment
        if self.accounting_service is None:
            raise SalesValidationError("سرویس دفترکل برای ثبت پرداخت پورسانت در دسترس نیست؛ درخواست در صف باقی ماند.")
        try:
            payload = json.loads(payment.get("request_payload_json") or "{}")
            txn = self.accounting_service.record_cash_transaction(payload, actor_user_id)
            cash_id = str((txn or {}).get("id") or payment.get("cash_transaction_id") or "")
            if not cash_id:
                found = self.accounting_service.database.connection.execute(
                    "SELECT id FROM cash_transactions WHERE idempotency_key=? LIMIT 1", (payment["idempotency_key"],)).fetchone()
                if not found:
                    raise SalesValidationError("پرداخت در دفترکل ثبت شد، اما شناسهٔ عملیات مالی پیدا نشد.")
                cash_id = str(found[0])
            transaction_no = str((txn or {}).get("transaction_no") or (txn or {}).get("transaction_no_snapshot") or "")
            with self.database.transaction() as conn:
                conn.execute("""UPDATE sales_broker_payments SET cash_transaction_id=?,transaction_no_snapshot=?,
                    status='ثبت‌شده',posted_at=?,last_error='' WHERE id=?""",
                    (cash_id, transaction_no, _now(), str(payment_id)))
                payment_notice_payload = {"reference_no": str(payment.get("reference_no") or ""),
                                          "transaction_no": transaction_no,
                                          "method_code": str(payment.get("method_code") or "")}
                payment_party_id = str(payment.get("party_id") or "")
                payment_party_name = str(payment.get("party_name_snapshot") or "")
                payment_amount = int(payment.get("amount_minor") or 0)
                payment_currency = str(payment.get("currency_code") or "IRT")
                payment_date = str(payment.get("jalali_date") or "")
                self._queue_broker_bale_notice(
                    conn, payment_party_id, payment_party_name, "payment_posted", str(payment_id),
                    str(payment.get("transaction_no_snapshot") or ""), payment_amount, payment_currency,
                    payment_date, payment_notice_payload)
                self._queue_broker_notification_bot_notice(
                    conn, payment_party_id, payment_party_name, "payment_posted", str(payment_id),
                    str(payment.get("transaction_no_snapshot") or ""), payment_amount, payment_currency,
                    payment_date, payment_notice_payload)
            return dict(self.database.connection.execute("SELECT * FROM sales_broker_payments WHERE id=?", (str(payment_id),)).fetchone())
        except Exception as exc:
            error = normalize_persian_display(str(exc) or exc.__class__.__name__)[:500]
            with self.database.transaction() as conn:
                conn.execute("UPDATE sales_broker_payments SET status='خطا',last_error=? WHERE id=? AND status<>'ثبت‌شده'",
                             (error, str(payment_id)))
            raise SalesValidationError("پرداخت در دفترکل نهایی نشد و در صف قابل‌پیگیری ماند: {}".format(error))

    def record_broker_payment(self, payload, actor_user_id):
        data = dict(payload or {})
        party_id = str(data.get("party_id") or "").strip()
        profile = self.database.connection.execute("SELECT * FROM sales_broker_profiles WHERE party_id=?", (party_id,)).fetchone()
        if not profile:
            raise SalesValidationError("پروندهٔ واسطه برای پرداخت پیدا نشد.")
        party = self.party_service.get_party(party_id) if self.party_service else None
        if not party or not party.get("is_active") or "broker" not in tuple(party.get("roles") or ()):
            raise SalesValidationError("برای پرداخت، پروندهٔ فعال با نقش واسطه‌گر لازم است.")
        amount = _amount(data.get("amount_minor"), "مبلغ پرداخت پورسانت")
        if amount <= 0:
            raise SalesValidationError("مبلغ پرداخت پورسانت باید بزرگ‌تر از صفر باشد.")
        currency = str(data.get("currency_code") or "").upper()
        if currency not in ("IRR", "IRT"):
            raise SalesValidationError("واحد پول پرداخت پورسانت معتبر نیست.")
        account_id = str(data.get("financial_account_id") or "").strip()
        account = next((item for item in self.financial_setup_service.get_accounts(active_only=True)
                        if str(item.get("id")) == account_id), None) if self.financial_setup_service else None
        if not account:
            raise SalesValidationError("صندوق یا حساب بانکی فعال برای پرداخت انتخاب کنید.")
        settings = self.financial_setup_service.get_settings() or {}
        if currency != str(settings.get("base_currency") or "").upper():
            raise SalesValidationError("واحد پول پرداخت باید با واحد پول پایهٔ صندوق‌ها و بانک‌ها برابر باشد.")
        gdate = _gregorian_date(data.get("gregorian_date")).isoformat()
        jalali = str(data.get("jalali_date") or "").strip()
        if not jalali:
            raise SalesValidationError("تاریخ شمسی پرداخت الزامی است.")
        method = "cash" if account.get("account_kind") == "cashbox" else "bank_transfer"
        payment_id = _id()
        now = _now()
        with self.database.transaction() as conn:
            # Recheck available balance while holding the sales-ledger write lock.
            ledger = self._broker_ledger_rows(conn, party_id)
            available_total = sum(int(item["available_minor"] or 0) for item in ledger
                                  if str(item["currency_code"]) == currency)
            if amount > available_total:
                raise SalesValidationError("مبلغ پرداخت از ماندهٔ قابل پرداخت واسطه بیشتر است؛ ماندهٔ قابل پرداخت {} است.".format(available_total))
            left = amount
            allocation_rows = []
            for item in ledger:
                if str(item["currency_code"]) != currency or left <= 0:
                    continue
                take = min(left, int(item["available_minor"] or 0))
                if take > 0:
                    allocation_rows.append((item, take))
                    left -= take
            if left:
                raise SalesValidationError("تخصیص پرداخت به ریز پورسانت‌ها کامل نشد؛ فهرست را تازه‌سازی کنید.")
            idempotency_key = "broker-payment:{}".format(payment_id)
            role = "customer" if "customer" in party.get("roles", ()) else str(party["roles"][0])
            finance_payload = {
                "transaction_type": "payment", "payment_target": "broker_commission",
                "party_id": party_id, "party_role": role, "financial_account_id": account_id,
                "amount_minor": amount, "currency_code": currency,
                "jalali_date": jalali, "gregorian_date": gdate,
                "method_code": method, "reference_no": str(data.get("reference_no") or "").strip(),
                "description": str(data.get("description") or "تسویه پورسانت واسطه {}".format(party.get("display_name") or "")).strip(),
                "allow_unallocated_advance": True, "idempotency_key": idempotency_key,
                "components": [{"component_type": method, "amount_minor": amount,
                                "financial_account_id": account_id}],
            }
            conn.execute("""INSERT INTO sales_broker_payments(
                id,party_id,party_name_snapshot,amount_minor,currency_code,jalali_date,gregorian_date,
                financial_account_id,method_code,reference_no,description,idempotency_key,status,
                request_payload_json,created_at,created_by_user_id
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (payment_id, party_id, str(party.get("display_name") or ""), amount, currency, jalali, gdate,
                 account_id, method, finance_payload["reference_no"], finance_payload["description"],
                 idempotency_key, "در انتظار ثبت", json.dumps(finance_payload, ensure_ascii=False, sort_keys=True),
                 now, str(actor_user_id)))
            for item, allocated in allocation_rows:
                conn.execute("""INSERT INTO sales_broker_payment_allocations(
                    id,payment_id,commission_entry_id,amount_minor,created_at,created_by_user_id
                ) VALUES(?,?,?,?,?,?)""",
                    (_id(), payment_id, item["id"], allocated, now, str(actor_user_id)))
        return self._post_broker_payment_record(payment_id, actor_user_id)

    def retry_broker_payment(self, payment_id, actor_user_id):
        return self._post_broker_payment_record(payment_id, actor_user_id)

    def _snapshot_header(self, payload, actor_user_id="system"):
        data = dict(payload or {})
        customer_id = str(data.get("customer_party_id") or "").strip()
        customer = self.party_service.get_party(customer_id) if customer_id else None
        if not customer or not customer.get("is_active") or "customer" not in customer.get("roles", ()):
            raise SalesValidationError("یک مشتری فعال از فهرست اشخاص انتخاب کنید.")
        if not str(customer.get("custom_code") or "").strip():
            ensure_code = getattr(self.party_service, "ensure_custom_code", None)
            if callable(ensure_code):
                ensure_code(customer_id, actor_user_id=actor_user_id or "system")
                customer = self.party_service.get_party(customer_id) or customer
        warehouse_id = str(data.get("warehouse_id") or "").strip()
        warehouse = self.catalog_service.get_warehouse(warehouse_id) if warehouse_id else None
        if not warehouse or not warehouse.get("is_active"):
            raise SalesValidationError("انبار فعال را انتخاب کنید.")
        jalali_date = str(data.get("jalali_date") or "").strip()
        gregorian = _gregorian_date(data.get("gregorian_date"))
        if not jalali_date:
            raise SalesValidationError("تاریخ شمسی فاکتور را وارد کنید.")
        settings = self.financial_setup_service.get_settings() or {}
        currency = str(settings.get("base_currency") or "")
        if currency not in ("IRR", "IRT"):
            raise SalesValidationError("واحد پول پایه در تنظیمات مالی مشخص نشده است.")
        return {"customer_party_id": customer_id, "customer_name_snapshot": customer.get("display_name", ""),
                "customer_identity_snapshot": customer.get("national_or_company_id", ""),
                "party_custom_code": normalize_party_code(customer.get("custom_code") or ""),
                "warehouse_id": warehouse_id, "warehouse_name_snapshot": warehouse.get("name", ""),
                "jalali_date": jalali_date, "gregorian_date": gregorian.isoformat(),
                "base_currency": currency, "notes": normalize_persian_display(data.get("notes") or "").strip(),
                "date_object": gregorian}

    def _snapshot_lines(self, raw_lines, allow_legacy_missing_weight=False, warehouse_id=None):
        if not raw_lines:
            raise SalesValidationError("فاکتور فروش باید دست‌کم یک ردیف کالا داشته باشد.")
        lines, calc = [], []
        for index, raw in enumerate(raw_lines, 1):
            item = dict(raw or {})
            product_id = str(item.get("product_id") or "").strip()
            product = self.catalog_service.get_product(product_id) if product_id else None
            if not product or not product.get("is_active"):
                raise SalesValidationError("کالای ردیف {} انتخاب نشده یا غیرفعال است.".format(index))
            package_id = str(item.get("package_id_snapshot") or item.get("package_id") or "").strip()
            package_record = None
            if package_id:
                package_list = self.catalog_service.get_product_packages(product_id, flow_type="فروش", active_only=True)
                package_record = next((p for p in package_list if str(p.get("id")) == package_id), None)
                if not package_record:
                    raise SalesValidationError("بسته‌بندی انتخاب‌شده برای فروش این کالا فعال یا معتبر نیست.")
                unit_id = str(package_record.get("count_unit_id") or item.get("sale_unit_id") or product.get("base_unit_id") or "").strip()
            else:
                unit_id = str(item.get("sale_unit_id") or product.get("base_unit_id") or "").strip()
            unit_option = next((u for u in product.get("units", ())
                                if str(u.get("unit_id")) == unit_id and u.get("is_active", 1)), None)
            if unit_option is None:
                selected = self.catalog_service.get_unit(unit_id)
                if not selected or not selected.get("is_active", 1):
                    raise SalesValidationError("واحد فروش انتخاب‌شده فعال یا معتبر نیست.")
                unit_option = {"unit_id": unit_id, "unit_name": selected.get("name", ""),
                               "unit_symbol": selected.get("symbol", ""), "dimension": selected.get("dimension", ""),
                               "conversion_mode": "ثابت" if unit_id == str(product.get("base_unit_id")) else "متغیر",
                               "factor_to_base": "1" if unit_id == str(product.get("base_unit_id")) else None,
                               "is_active": 1}
            sale_qty = _decimal(item.get("sale_quantity"), "مقدار فروش ردیف {}".format(index), positive=True)
            mode, factor = unit_option.get("conversion_mode") or "ثابت", unit_option.get("factor_to_base")
            base_unit = self.catalog_service.get_unit(product["base_unit_id"])
            if not base_unit:
                raise SalesValidationError("واحد پایه کالا پیدا نشد.")
            unit_name = unit_option.get("unit_name") or unit_option.get("unit_symbol") or base_unit.get("name", "")
            package_name_snapshot = package_type_name_snapshot = ""
            package_content_quantity_snapshot = package_content_unit_name_snapshot = ""
            package_base_quantity_per_package_snapshot = ""
            if package_record:
                unit_name = str(package_record.get("package_name") or unit_name)
                mode, factor = "ثابت", str(package_record.get("content_base_quantity") or "")
                package_name_snapshot = str(package_record.get("package_name") or "")
                package_type_name_snapshot = str(package_record.get("packaging_type_name") or "")
                package_content_quantity_snapshot = str(package_record.get("content_quantity") or "")
                package_content_unit_name_snapshot = str(package_record.get("content_unit_name") or "")
                package_base_quantity_per_package_snapshot = str(package_record.get("content_base_quantity") or "")
            price_mode = str(item.get("price_basis_mode") or "وزن")
            if price_mode not in ("وزن", "بسته‌بندی"):
                raise SalesValidationError("مبنای قیمت ردیف معتبر نیست.")
            raw_weight = item.get("sale_weight_value_snapshot", item.get("sale_weight_value", ""))
            weight_unit_id = str(item.get("sale_weight_unit_id") or "").strip()
            weight_unit = self.catalog_service.get_unit(weight_unit_id) if weight_unit_id else None
            if package_record and base_unit.get("dimension") == "وزن" and not (
                    str(raw_weight or "").strip() and weight_unit):
                # Compatibility fallback for older callers without explicit price-basis
                # snapshots. New UI requests carry the selected commercial unit (often kg)
                # and must not be overwritten with a gram-based package content unit.
                package_content_unit = self.catalog_service.get_unit(package_record.get("content_unit_id")) or {}
                if package_content_unit.get("dimension") == "وزن":
                    raw_weight = _decimal_text(sale_qty * Decimal(str(package_record.get("content_quantity") or "0")))
                    weight_unit = package_content_unit
            if not str(raw_weight or "").strip():
                package_unit = self.catalog_service.get_unit(unit_id)
                if package_unit and package_unit.get("dimension") == "وزن":
                    raw_weight, weight_unit = item.get("sale_quantity"), package_unit
                elif base_unit.get("dimension") == "وزن" and allow_legacy_missing_weight:
                    raw_weight, weight_unit = item.get("base_quantity") or "", base_unit
                elif base_unit.get("dimension") == "وزن" and price_mode == "وزن":
                    raise SalesValidationError("وزن واقعی فروش را مستقل از نوع بسته‌بندی وارد کنید.")
            if str(raw_weight or "").strip():
                weight_value = _decimal(raw_weight, "وزن واقعی ردیف {}".format(index), positive=True)
                if not weight_unit or not weight_unit.get("is_active", 1) or weight_unit.get("dimension") != "وزن":
                    raise SalesValidationError("واحد وزن واقعی باید از واحدهای فعال گروه وزن انتخاب شود.")
                weight_id, weight_name = str(weight_unit.get("id") or ""), weight_unit.get("name", "")
            else:
                weight_value, weight_id, weight_name = None, "", ""
            if price_mode == "وزن" and weight_value is None:
                raise SalesValidationError("برای قیمت‌گذاری وزنی، وزن واقعی و واحد وزن الزامی است.")
            if package_record:
                base_qty = sale_qty * Decimal(str(package_record.get("content_base_quantity") or "0"))
                if base_qty <= 0:
                    raise SalesValidationError("ضریب تبدیل بسته‌بندی به واحد پایهٔ کالا معتبر نیست.")
            elif base_unit.get("dimension") == "وزن" and weight_value is not None:
                wf, bf = _weight_unit_factor_to_kg(weight_unit), _weight_unit_factor_to_kg(base_unit)
                if wf is None or bf is None or bf <= 0:
                    raise SalesValidationError("برای واحد وزن سفارشی، ضریب تبدیل به کیلوگرم تعریف کنید.")
                base_qty = weight_value * wf / bf
            elif mode == "متغیر" and base_unit.get("dimension") != "وزن":
                actual_base_raw = item.get("actual_base_quantity")
                base_qty = (_decimal(actual_base_raw, "مقدار واقعی به واحد پایه ردیف {}".format(index), positive=True)
                            if str(actual_base_raw or "").strip() else Decimal("0"))
            elif str(unit_id) == str(product.get("base_unit_id")):
                base_qty, mode, factor = sale_qty, "ثابت", "1"
            elif mode == "ثابت" and factor not in (None, ""):
                base_qty = sale_qty * Decimal(str(factor))
            else:
                base_qty = Decimal("0")
            tare_grams_text = net_kg_text = tare_kg_text = gross_kg_text = ""
            # UI/new integrations enter tare per container in kilograms. Keep
            # grams in the legacy column for compatibility with prior records.
            raw_tare_kg = str(item.get("tare_per_package_kg", "") or "").strip()
            if raw_tare_kg:
                tare_each_kg = _decimal(raw_tare_kg, "وزن ظرف هر ظرف (کیلوگرم) ردیف {}".format(index))
                tare_grams = tare_each_kg * Decimal("1000")
            else:
                raw_tare = str(item.get("tare_per_package_grams", item.get("tare_per_package_grams_snapshot", "")) or "").strip()
                tare_grams = _decimal(raw_tare, "وزن ظرف هر ظرف (گرم) ردیف {}".format(index)) if raw_tare else Decimal("0")
            if tare_grams < 0:
                raise SalesValidationError("وزن ظرف هر ظرف نمی‌تواند منفی باشد.")

            raw_container_count = str(item.get("container_count", item.get("container_count_snapshot", "")) or "").strip()
            if raw_container_count:
                container_count = _decimal(raw_container_count, "تعداد ظرف ردیف {}".format(index), positive=True)
            else:
                # Compatibility for integrations and historical draft payloads
                # that predate the explicit container-count field. Unit options
                # from some catalog versions omit ``dimension``; resolve the
                # selected unit directly rather than mistaking kilograms for
                # container count. Loose weight-based sales default to one
                # container, while count/package units follow the sold quantity.
                sale_unit_dimension = str(unit_option.get("dimension") or "")
                if not sale_unit_dimension and not package_record:
                    selected_sale_unit = self.catalog_service.get_unit(unit_id) or {}
                    sale_unit_dimension = str(selected_sale_unit.get("dimension") or "")
                inferred_count = sale_qty if (package_record or sale_unit_dimension != "وزن") else Decimal("1")
                container_count = inferred_count if inferred_count == inferred_count.to_integral_value() else Decimal("1")
            if container_count != container_count.to_integral_value():
                raise SalesValidationError("تعداد ظرف باید عدد صحیح باشد.")
            if tare_grams > 0 and container_count <= 0:
                raise SalesValidationError("برای وزن ظرف، تعداد ظرف باید حداقل یک باشد.")

            weight_factor = _weight_unit_factor_to_kg(weight_unit) if weight_value is not None else None
            if tare_grams > 0 and (weight_value is None or weight_factor is None):
                raise SalesValidationError(
                    "برای محاسبهٔ وزن ناخالص، وزن خالص ردیف {} باید مشخص باشد.".format(index))
            if weight_value is not None and weight_factor is not None:
                # The price basis is net product weight. Gross weight adds
                # (tare per container × explicit container count) exactly once.
                net_kg = weight_value * weight_factor
                tare_kg = container_count * tare_grams / Decimal("1000")
                gross_kg = net_kg + tare_kg
                net_kg_text = _decimal_text(net_kg)
                tare_kg_text = _decimal_text(tare_kg)
                gross_kg_text = _decimal_text(gross_kg)
                tare_grams_text = _decimal_text(tare_grams)
            unit_price = _amount(item.get("unit_price_minor"), "قیمت واحد")
            line_discount = _amount(item.get("line_discount_minor", 0), "تخفیف ردیف")
            category = str(item.get("tax_category") or "taxable")
            vat_getter = getattr(self.financial_setup_service, "get_effective_vat_rate", None) or getattr(self.financial_setup_service, "get_vat_rate", None)
            vat_rate = str(vat_getter() if callable(vat_getter) else (item.get("vat_rate_snapshot") or "10"))
            if price_mode == "وزن":
                pricing_quantity, pricing_unit = weight_value, weight_name
            else:
                pricing_quantity, pricing_unit = sale_qty, unit_name
            allocations = []
            for allocation in (item.get("allocations") or ()):
                alloc = dict(allocation or {})
                source_id = str(alloc.get("source_id") or "").strip()
                alloc_qty = _decimal(alloc.get("base_quantity"), "مقدار تخصیص منبع", positive=True)
                if not source_id:
                    raise SalesValidationError("هر تخصیص فروش باید منبع موجودی مشخص داشته باشد.")
                # Snapshot the actual source identity from the inventory database.
                # Proformas intentionally do not reserve or validate available quantity;
                # the balance is rechecked atomically before invoice confirmation.
                source_row = self.inventory_service.database.connection.execute(
                    "SELECT * FROM inventory_sources WHERE id=? AND source_status='فعال'", (source_id,)
                ).fetchone()
                if not source_row or str(source_row["product_id"]) != product_id:
                    raise SalesValidationError("منبع انتخاب‌شده به این کالا تعلق ندارد یا دیگر فعال نیست.")
                source = dict(source_row)
                contract = dict(source)
                if source.get("source_type") == "امانی" and str(contract.get("commission_mode") or "بدون قرارداد") == "بدون قرارداد":
                    try:
                        addendum = self.inventory_service.database.connection.execute(
                            "SELECT * FROM inventory_source_commission_contracts WHERE source_id=? ORDER BY created_at DESC,id DESC LIMIT 1",
                            (source_id,),
                        ).fetchone()
                    except Exception:
                        addendum = None
                    if addendum:
                        contract.update(dict(addendum))
                allocations.append({"source_id": source_id, "base_quantity": _decimal_text(alloc_qty),
                                    "owner_name_snapshot": str(source.get("owner_name") or alloc.get("owner_name_snapshot") or ""),
                                    "owner_party_id_snapshot": str(source.get("owner_party_id") or alloc.get("owner_party_id_snapshot") or ""),
                                    "source_type_snapshot": str(source.get("source_type") or alloc.get("source_type_snapshot") or ""),
                                    "cargo_mark_snapshot": str(source.get("cargo_mark") or alloc.get("cargo_mark_snapshot") or ""),
                                    "source_document_no_snapshot": str(source.get("source_document_no") or source.get("consignment_no") or alloc.get("source_document_no_snapshot") or ""),
                                    "consignment_no_snapshot": str(source.get("consignment_no") or alloc.get("consignment_no_snapshot") or ""),
                                    "consignment_id_snapshot": str(source.get("consignment_id") or alloc.get("consignment_id_snapshot") or ""),
                                    "source_line_id_snapshot": str(source.get("source_line_id") or alloc.get("source_line_id_snapshot") or ""),
                                    "commission_mode": str(contract.get("commission_mode") or alloc.get("commission_mode") or ""),
                                    "commission_value": str(contract.get("commission_value") or alloc.get("commission_value") or ""),
                                    "commission_unit_name_snapshot": str(contract.get("commission_unit_name") or alloc.get("commission_unit_name_snapshot") or ""),
                                    "commission_factor_to_base": str(contract.get("commission_factor_to_base") or alloc.get("commission_factor_to_base") or "")})
            owner_override_raw = str(item.get("owner_commission_rate_percent") or "").strip()
            broker_line_raw = str(item.get("broker_rate_percent") or "").strip()
            owner_override = format(self._broker_rate(owner_override_raw, "درصد حق‌العمل این کالا"), "f") if owner_override_raw else ""
            broker_line_rate = format(self._broker_rate(broker_line_raw, "درصد واسطه برای این کالا"), "f") if broker_line_raw else ""
            lines.append({
                "id": str(item.get("id") or _id()), "line_no": index,
                "owner_commission_rate_percent": owner_override,
                "broker_rate_percent": broker_line_rate,
                "product_id": product_id, "product_code_snapshot": product.get("product_code", ""),
                "product_name_snapshot": product.get("name", ""),
                "sale_unit_id": unit_id, "sale_unit_name_snapshot": unit_name,
                "conversion_mode": mode, "factor_to_base_snapshot": str(factor) if factor is not None else None,
                "sale_quantity": _decimal_text(sale_qty), "base_unit_id": product["base_unit_id"],
                "base_unit_name_snapshot": base_unit.get("name", ""), "base_quantity": _decimal_text(base_qty),
                "sale_weight_value_snapshot": _decimal_text(weight_value) if weight_value is not None else "",
                "sale_weight_unit_id": weight_id, "sale_weight_unit_name_snapshot": weight_name,
                "price_basis_mode": price_mode,
                "package_id_snapshot": str(package_record.get("id") or "") if package_record else "",
                "package_name_snapshot": package_name_snapshot,
                "package_type_name_snapshot": package_type_name_snapshot,
                "package_content_quantity_snapshot": package_content_quantity_snapshot,
                "package_content_unit_name_snapshot": package_content_unit_name_snapshot,
                "package_base_quantity_per_package_snapshot": package_base_quantity_per_package_snapshot,
                "tare_per_package_grams_snapshot": tare_grams_text,
                "container_count_snapshot": _decimal_text(container_count),
                "net_weight_kg_snapshot": net_kg_text,
                "tare_weight_kg_snapshot": tare_kg_text,
                "gross_weight_kg_snapshot": gross_kg_text,
                # The invoice mark is a derived, immutable display snapshot; never
                # trust free text from the sales form when source allocations exist.
                "cargo_mark": format_allocation_cargo_mark(allocations, base_unit.get("name", "")),
                "unit_price_minor": unit_price, "line_discount_minor": line_discount,
                "tax_category": category, "vat_rate_snapshot": vat_rate,
                "notes": normalize_persian_display(item.get("notes") or "").strip(),
                "allocations": allocations,
            })
            if warehouse_id:
                # Store-owned stock from confirmed supplier purchases is assigned
                # automatically to its immutable supplier source.  Only consigned
                # sources remain a manual owner/commission choice for the operator.
                lines[-1]["allocations"] = self.prepare_source_allocations(
                    product_id, warehouse_id, base_qty, allocations,
                )
                lines[-1]["cargo_mark"] = format_allocation_cargo_mark(
                    lines[-1]["allocations"], base_unit.get("name", ""),
                )
            calc.append({"product_id": product_id, "quantity": sale_qty,
                         "pricing_quantity": pricing_quantity, "pricing_unit_code": pricing_unit,
                         "unit_code": unit_name, "unit_price_minor": unit_price,
                         "line_discount_minor": line_discount, "tax_category": category,
                         "vat_rate_snapshot": vat_rate})
        return lines, calc

    def _validated_allocations(self, line, warehouse_id, require=True):
        base_qty = Decimal(str(line.get("base_quantity") or "0"))
        if base_qty <= 0:
            raise SalesValidationError("مقدار معتبر این کالا به واحد پایه ثبت نشده است؛ برای واحد با ضریب ثابت، ضریب تبدیل را در مدیریت کالا تعریف کنید و برای واحد با ضریب متغیر، مقدار واقعی به واحد پایه را در ردیف فروش وارد کنید.")
        allocations = line.get("allocations") or []
        total = sum((Decimal(str(row["base_quantity"])) for row in allocations), Decimal("0"))
        if not allocations and not require:
            return []
        if total != base_qty:
            raise SalesValidationError("جمع تخصیص منابع موجودی باید دقیقاً برابر مقدار فروش به واحد پایه باشد؛ برای کالای «{}» تخصیص را اصلاح کنید.".format(line.get("product_name_snapshot", "")))
        seen = set()
        for allocation in allocations:
            source_id = allocation["source_id"]
            if source_id in seen:
                raise SalesValidationError("یک منبع موجودی در یک ردیف فروش نباید دوبار انتخاب شود.")
            seen.add(source_id)
            source = self.inventory_service.database.connection.execute(
                "SELECT * FROM inventory_sources WHERE id=? AND source_status='فعال'", (source_id,)
            ).fetchone()
            if not source or str(source["product_id"]) != str(line["product_id"]):
                raise SalesValidationError("یکی از منابع انتخاب‌شده متعلق به کالای این ردیف نیست یا دیگر فعال نیست.")
            balance = self.inventory_service.get_source_balance(source_id, warehouse_id, "قابل برداشت")
            if Decimal(str(allocation["base_quantity"])) > balance:
                raise SalesValidationError("موجودی منبع انتخاب‌شده کافی نیست؛ تخصیص را به‌روزرسانی کنید.")
            source_data = dict(source)
            is_purchase_source = source_data.get("source_type") == "خرید"
            allocation["owner_name_snapshot"] = (
                source_data.get("supplier_name") or source_data.get("owner_name", "")
                if is_purchase_source else source_data.get("owner_name", "")
            )
            allocation["owner_party_id_snapshot"] = (
                source_data.get("supplier_party_id") or ""
                if is_purchase_source else source_data.get("owner_party_id", "")
            )
            allocation["source_type_snapshot"] = source_data.get("source_type", "")
            allocation["cargo_mark_snapshot"] = source["cargo_mark"]
            allocation["source_document_no_snapshot"] = source["source_document_no"] or source["consignment_no"]
            allocation["consignment_no_snapshot"] = source["consignment_no"]
            allocation["consignment_id_snapshot"] = source["consignment_id"]
            allocation["source_line_id_snapshot"] = source["source_line_id"]
            if source["source_type"] == "امانی" and not normalize_persian_display(str(source["cargo_mark"] or "")).strip():
                raise SalesValidationError(
                    "محموله {} علامت بار ندارد؛ ابتدا علامت بار را در اطلاعات محموله اصلاح کنید.".format(
                        source["consignment_no"] or source.get("source_document_no") or source_id
                    )
                )
            contract = dict(source)
            if source["source_type"] == "امانی" and str(contract.get("commission_mode") or "بدون قرارداد") == "بدون قرارداد":
                try:
                    addendum = self.inventory_service.database.connection.execute(
                        "SELECT * FROM inventory_source_commission_contracts WHERE source_id=? ORDER BY created_at DESC,id DESC LIMIT 1",
                        (source_id,),
                    ).fetchone()
                except Exception:
                    addendum = None
                if addendum:
                    contract.update(dict(addendum))
            allocation["commission_mode"] = contract.get("commission_mode") or "بدون قرارداد"
            allocation["commission_value"] = contract.get("commission_value") or ""
            allocation["commission_unit_name_snapshot"] = contract.get("commission_unit_name") or ""
            allocation["commission_factor_to_base"] = contract.get("commission_factor_to_base") or ""
            if source["source_type"] == "امانی" and allocation["commission_mode"] == "بدون قرارداد":
                raise SalesValidationError("برای محموله {} هنوز قرارداد حق‌العمل ثبت نشده است؛ پیش از فروش باید قرارداد این بار مشخص شود.".format(
                    source["consignment_no"]))
        return allocations

    def _resolve_source_cargo_mark(self, source_row=None, source_type_fallback="", source_line_id_fallback=""):
        """Resolve a genuine mark from inventory or its originating document DB.

        Inventory, purchase and consignment records are stored in separate
        SQLite files. Older inventory source rows can therefore have an empty
        or generic cargo_mark even while the original receipt line still has it.
        This lookup is read-only and never mutates stock/document snapshots.
        """
        data = dict(source_row or {})
        source_type = str(data.get("source_type") or source_type_fallback or "").strip()
        source_line_id = str(data.get("source_line_id") or source_line_id_fallback or "").strip()
        mark = str(data.get("cargo_mark") or "").strip()
        if mark and not _is_generic_inventory_cargo_mark(mark):
            return mark
        try:
            if source_type == "خرید":
                inventory_service = getattr(self, "inventory_service", None)
                purchase_db = getattr(inventory_service, "purchase_database", None)
                connection = getattr(purchase_db, "connection", None)
                if connection is not None and source_line_id:
                    if source_line_id.startswith("purchase:"):
                        source_line_id = source_line_id.split(":", 1)[1]
                    row = connection.execute(
                        "SELECT cargo_mark FROM purchase_invoice_lines WHERE id=?",
                        (source_line_id,),
                    ).fetchone()
                    candidate = str(row["cargo_mark"] or "").strip() if row else ""
                    if candidate and not _is_generic_inventory_cargo_mark(candidate):
                        return candidate
            elif source_type == "امانی":
                consignment_db = getattr(self, "consignment_service", None)
                connection = getattr(getattr(consignment_db, "database", None), "connection", None)
                if connection is not None and source_line_id:
                    row = connection.execute(
                        "SELECT cargo_mark FROM consignment_lines WHERE id=?",
                        (source_line_id,),
                    ).fetchone()
                    candidate = str(row["cargo_mark"] or "").strip() if row else ""
                    if candidate and not _is_generic_inventory_cargo_mark(candidate):
                        return candidate
        except Exception:
            # Missing legacy tables/columns must not prevent invoice opening.
            return ""
        return ""

    def get_sellable_sources(self, product_id, warehouse_id, search=""):
        rows = self.inventory_service.list_balances(search=search, warehouse_id=warehouse_id, include_zero=False)
        result = []
        for row in rows:
            if str(row.get("product_id")) != str(product_id) or row.get("stock_state") != "قابل برداشت":
                continue
            balance = Decimal(str(row.get("balance") or "0"))
            if balance <= 0:
                continue
            commission_mode = row.get("commission_mode", "بدون قرارداد")
            commission_value = row.get("commission_value", "")
            if row.get("source_type") == "امانی" and commission_mode == "بدون قرارداد":
                addendum = self.inventory_service.database.connection.execute(
                    "SELECT commission_mode,commission_value FROM inventory_source_commission_contracts WHERE source_id=? ORDER BY created_at DESC,id DESC LIMIT 1",
                    (str(row["id"]),),
                ).fetchone()
                if addendum:
                    commission_mode, commission_value = addendum["commission_mode"], addendum["commission_value"]
            source_type = row.get("source_type", "امانی")
            supplier_name = row.get("supplier_name", "")
            supplier_party_id = row.get("supplier_party_id", "")
            cargo_mark = self._resolve_source_cargo_mark(row, source_type, row.get("source_line_id", ""))
            result.append({"source_id": str(row["id"]), "product_id": str(row["product_id"]),
                           "product_name": row.get("product_name", ""), "warehouse_id": str(row.get("warehouse_id")),
                           "warehouse_name": row.get("warehouse_name", ""), "source_type": source_type,
                           "source_document_no": row.get("source_document_no") or row.get("consignment_no", ""),
                           "consignment_no": row.get("consignment_no", ""),
                           "consignment_id": row.get("consignment_id", ""),
                           "source_line_id": row.get("source_line_id", ""),
                           "created_at": row.get("created_at", ""),
                           "source_document_date": row.get("source_document_date", ""),
                           "source_document_created_at": row.get("source_document_created_at", ""),
                           "opening_quantity": row.get("opening_quantity", ""),
                           "owner_party_id": (supplier_party_id if source_type == "خرید" else row.get("owner_party_id", "")),
                           "owner_name": (supplier_name or row.get("owner_name", "") if source_type == "خرید" else row.get("owner_name", "")),
                           "supplier_party_id": supplier_party_id,
                           "supplier_name": supplier_name, "cargo_mark": cargo_mark,
                           "grade": row.get("grade", ""), "base_unit_name": row.get("base_unit_name", ""),
                           "commission_mode": commission_mode, "commission_value": commission_value,
                           "commission_unit_name": row.get("commission_unit_name", ""),
                           "commission_factor_to_base": row.get("commission_factor_to_base", ""),
                           "balance": balance})
        return result

    def prepare_source_allocations(self, product_id, warehouse_id, base_quantity,
                                   existing_allocations=(), preferred_source_ids=()):
        """Preserve explicit consignment choices and auto-assign purchased stock.

        Store-owned purchase lots are assigned FIFO by supplier purchase date.
        When the user explicitly picks a consignment source in the warehouse
        stock picker, that source is authoritative for this sales line; it must
        not silently be replaced by an available purchased lot of the same item.
        """
        needed = Decimal(str(base_quantity or "0"))
        if not needed.is_finite() or needed < 0:
            raise SalesValidationError("مقدار پایه برای تخصیص منبع معتبر نیست.")
        explicit_consigned = []
        manual_total = Decimal("0")

        preferred_ids = [str(item or "").strip() for item in (preferred_source_ids or ()) if str(item or "").strip()]
        preferred_source = None
        if preferred_ids:
            # This selection comes from the live stock picker, which exposes one
            # row per source. Re-check the source and its live balance before
            # trusting the user's source choice.
            sellable_sources = self.get_sellable_sources(product_id, warehouse_id)
            sources_by_id = {str(row.get("source_id") or ""): row for row in sellable_sources}
            preferred_source = next((sources_by_id.get(source_id) for source_id in preferred_ids
                                     if sources_by_id.get(source_id) is not None), None)
            if preferred_source is None:
                raise SalesValidationError(
                    "منبع موجودی انتخاب‌شده دیگر قابل برداشت نیست؛ دوباره از «انتخاب از موجودی» منبع را انتخاب کنید."
                )

        if preferred_source and str(preferred_source.get("source_type") or "") == "امانی":
            # The stock picker explicitly selected this consignment shipment.
            # Do not let automatic FIFO assignment of store-purchased stock mask
            # that choice just because the same product also exists in purchases.
            available = Decimal(str(preferred_source.get("balance") or "0"))
            if not available.is_finite() or available <= 0:
                raise SalesValidationError("محموله امانی انتخاب‌شده موجودی قابل برداشت ندارد.")
            if needed > available:
                source_no = preferred_source.get("consignment_no") or preferred_source.get("source_document_no") or "محموله انتخاب‌شده"
                unit_name = preferred_source.get("base_unit_name") or "واحد پایه"
                raise SalesValidationError(
                    "موجودی محموله امانی {} کافی نیست؛ مانده {} {} است. مقدار فروش را اصلاح کنید یا منبع دیگری انتخاب کنید."
                    .format(source_no, _decimal_text(available), unit_name)
                )
            explicit_consigned.append({
                "source_id": str(preferred_source.get("source_id") or ""),
                "base_quantity": _decimal_text(needed),
                "owner_name_snapshot": preferred_source.get("owner_name") or "",
                "owner_party_id_snapshot": preferred_source.get("owner_party_id") or "",
                "source_type_snapshot": "امانی",
                "cargo_mark_snapshot": preferred_source.get("cargo_mark") or "",
                "source_document_no_snapshot": preferred_source.get("source_document_no") or preferred_source.get("consignment_no") or "",
                "consignment_no_snapshot": preferred_source.get("consignment_no") or "",
                "consignment_id_snapshot": preferred_source.get("consignment_id") or "",
                "source_line_id_snapshot": preferred_source.get("source_line_id") or "",
                "commission_mode": preferred_source.get("commission_mode") or "بدون قرارداد",
                "commission_value": preferred_source.get("commission_value") or "",
                "commission_unit_name_snapshot": preferred_source.get("commission_unit_name") or "",
                "commission_factor_to_base": preferred_source.get("commission_factor_to_base") or "",
            })
            manual_total = needed
        else:
            for raw in (existing_allocations or ()):
                allocation = dict(raw or {})
                source_id = str(allocation.get("source_id") or "").strip()
                if not source_id:
                    continue
                source_row = self.inventory_service.database.connection.execute(
                    "SELECT * FROM inventory_sources WHERE id=? AND source_status='فعال'",
                    (source_id,),
                ).fetchone()
                if not source_row:
                    raise SalesValidationError("یکی از منابع انتخاب‌شده دیگر فعال نیست؛ تخصیص را دوباره بررسی کنید.")
                source_data = dict(source_row)
                if str(source_data.get("source_type") or "") == "امانی":
                    quantity = Decimal(str(allocation.get("base_quantity") or "0"))
                    if not quantity.is_finite() or quantity <= 0:
                        raise SalesValidationError("مقدار تخصیص دستی بار امانی معتبر نیست.")
                    # Refresh historical/manual snapshots from the registered
                    # source so an old empty snapshot does not blank the mark
                    # column when the line is loaded and edited again.
                    allocation["source_type_snapshot"] = source_data.get("source_type") or "امانی"
                    resolved_mark = self._resolve_source_cargo_mark(source_data)
                    previous_mark = str(allocation.get("cargo_mark_snapshot") or "").strip()
                    allocation["cargo_mark_snapshot"] = resolved_mark or (
                        previous_mark if not _is_generic_inventory_cargo_mark(previous_mark) else ""
                    )
                    allocation["owner_name_snapshot"] = source_data.get("owner_name") or allocation.get("owner_name_snapshot") or ""
                    allocation["owner_party_id_snapshot"] = source_data.get("owner_party_id") or allocation.get("owner_party_id_snapshot") or ""
                    allocation["source_document_no_snapshot"] = (
                        source_data.get("source_document_no") or source_data.get("consignment_no")
                        or allocation.get("source_document_no_snapshot") or ""
                    )
                    allocation["consignment_no_snapshot"] = source_data.get("consignment_no") or allocation.get("consignment_no_snapshot") or ""
                    allocation["consignment_id_snapshot"] = source_data.get("consignment_id") or allocation.get("consignment_id_snapshot") or ""
                    allocation["source_line_id_snapshot"] = source_data.get("source_line_id") or allocation.get("source_line_id_snapshot") or ""
                    explicit_consigned.append(allocation)
                    manual_total += quantity
        if manual_total > needed:
            raise SalesValidationError("مقدار بار امانی تخصیص‌یافته از مقدار فروش بیشتر است.")

        remaining = needed - manual_total
        automatic_purchases = []
        if remaining > 0 and self.inventory_service is not None:
            purchase_sources = [
                row for row in self.get_sellable_sources(product_id, warehouse_id)
                if row.get("source_type") != "امانی"
            ]
            purchase_sources.sort(key=lambda row: (
                str(row.get("source_document_date") or "9999-99-99"),
                str(row.get("source_document_created_at") or row.get("created_at") or ""),
                str(row.get("source_document_no") or ""), str(row.get("source_id") or ""),
            ))
            for source in purchase_sources:
                if remaining <= 0:
                    break
                available = Decimal(str(source.get("balance") or "0"))
                if available <= 0:
                    continue
                assigned = min(available, remaining)
                automatic_purchases.append({
                    "source_id": str(source["source_id"]),
                    "base_quantity": _decimal_text(assigned),
                    "owner_name_snapshot": source.get("supplier_name") or source.get("owner_name") or "موجودی فروشگاه",
                    "owner_party_id_snapshot": source.get("supplier_party_id") or source.get("owner_party_id") or "",
                    "source_type_snapshot": source.get("source_type") or "خرید",
                    "cargo_mark_snapshot": source.get("cargo_mark") or "",
                    "source_document_no_snapshot": source.get("source_document_no") or "",
                    "consignment_no_snapshot": source.get("consignment_no") or "",
                    "consignment_id_snapshot": source.get("consignment_id") or "",
                    "source_line_id_snapshot": source.get("source_line_id") or "",
                    "commission_mode": source.get("commission_mode") or "بدون قرارداد",
                    "commission_value": source.get("commission_value") or "",
                    "commission_unit_name_snapshot": source.get("commission_unit_name") or "",
                    "commission_factor_to_base": source.get("commission_factor_to_base") or "",
                })
                remaining -= assigned
        return explicit_consigned + automatic_purchases

    @staticmethod
    def _normalize_transport_cost(raw, leg_code):
        data = dict(raw or {})
        mode = str(data.get("calculation_mode") or "مبلغ ثابت")
        if mode not in ("مبلغ ثابت", "درصد"):
            raise SalesValidationError("روش محاسبه هزینه حمل معتبر نیست.")
        input_value = _decimal(data.get("input_value", 0), "هزینه حمل")
        basis = _amount(data.get("calculation_basis", 0), "مبنای محاسبه هزینه")
        if mode == "مبلغ ثابت":
            if input_value != input_value.to_integral_value():
                raise SalesValidationError("هزینه حمل ثابت باید عدد صحیح در واحد پول پایه باشد.")
            total = int(input_value)
        else:
            if input_value > Decimal("100") or (input_value > 0 and basis <= 0):
                raise SalesValidationError("برای هزینه درصدی، مبنای مثبت و نرخ حداکثر ۱۰۰ درصد لازم است.")
            total = int((Decimal(basis) * input_value / Decimal("100")).quantize(
                Decimal("1"), rounding="ROUND_HALF_UP")) if input_value > 0 else 0
        payer = str(data.get("actual_payer_type") or "فروشگاه")
        bearer = str(data.get("bearer_mode") or payer)
        if payer not in ("فروشگاه", "مشتری"):
            raise SalesValidationError("پرداخت‌کننده اولیه هزینه حمل معتبر نیست.")
        if bearer not in ("فروشگاه", "مشتری", "مشترک"):
            raise SalesValidationError("مسئول نهایی هزینه حمل معتبر نیست.")
        allocation_mode = str(data.get("allocation_mode") or "درصد")
        if allocation_mode not in ("درصد", "مبلغ ثابت"):
            raise SalesValidationError("روش تقسیم هزینه حمل معتبر نیست.")
        if bearer == "مشترک":
            if allocation_mode == "درصد":
                customer_pct = _decimal(data.get("customer_share_percent", 0), "سهم درصدی مشتری")
                shop_pct = _decimal(data.get("shop_share_percent", 0), "سهم درصدی فروشگاه")
                if customer_pct + shop_pct != Decimal("100"):
                    raise SalesValidationError("مجموع سهم درصدی مشتری و فروشگاه باید دقیقاً ۱۰۰ درصد باشد.")
                customer_amount = int((Decimal(total) * customer_pct / Decimal("100")).quantize(
                    Decimal("1"), rounding="ROUND_HALF_UP"))
                shop_amount = total - customer_amount
            else:
                customer_amount = _amount(data.get("customer_share_amount", 0), "سهم ثابت مشتری")
                shop_amount = _amount(data.get("shop_share_amount", 0), "سهم ثابت فروشگاه")
                if customer_amount + shop_amount != total:
                    raise SalesValidationError("مجموع سهم‌های ثابت باید دقیقاً برابر کل هزینه حمل باشد.")
                customer_pct = (Decimal(customer_amount) * Decimal("100") / Decimal(total)
                                if total else Decimal("0"))
                shop_pct = Decimal("100") - customer_pct if total else Decimal("0")
        elif bearer == "مشتری":
            customer_pct, shop_pct, customer_amount, shop_amount = Decimal("100"), Decimal("0"), total, 0
        else:
            customer_pct, shop_pct, customer_amount, shop_amount = Decimal("0"), Decimal("100"), 0, total
        return {
            "id": _id(), "leg_code": leg_code, "calculation_mode": mode,
            "input_value": str(input_value), "calculation_basis": basis, "total_amount": total,
            "actual_payer_type": payer, "bearer_mode": bearer, "allocation_mode": allocation_mode,
            "customer_share_percent": str(customer_pct), "shop_share_percent": str(shop_pct),
            "customer_share_amount": customer_amount, "shop_share_amount": shop_amount,
            "notes": normalize_persian_display(data.get("notes") or "").strip(),
        }

    def _snapshot_transport_costs(self, payload):
        raw = (payload or {}).get("transport_costs") or {}
        if not raw:
            legacy = _amount((payload or {}).get("freight_minor", 0), "هزینه حمل")
            raw = {"to_depot": {"calculation_mode": "مبلغ ثابت", "input_value": legacy,
                                "actual_payer_type": "فروشگاه", "bearer_mode": "مشتری" if legacy else "فروشگاه"}}
        result = [self._normalize_transport_cost(raw.get(code, {}), code)
                  for code in ("to_depot", "depot_to_warehouse")]
        # A customer-borne freight amount is receivable from the customer only
        # when the shop paid it first. If the customer paid the carrier directly,
        # do not add it to the customer's invoice balance.
        customer_reimbursable_freight = sum(
            int(item.get("customer_share_amount") or 0)
            for item in result if item.get("actual_payer_type") == "فروشگاه"
        )
        return result, customer_reimbursable_freight

    @staticmethod
    def _insert_transport_costs(conn, invoice_id, costs):
        for cost in costs:
            conn.execute("""INSERT INTO sales_transport_costs(
                id,invoice_id,leg_code,calculation_mode,input_value,calculation_basis,total_amount,
                actual_payer_type,bearer_mode,allocation_mode,customer_share_percent,shop_share_percent,
                customer_share_amount,shop_share_amount,notes
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (cost["id"], str(invoice_id), cost["leg_code"], cost["calculation_mode"], cost["input_value"],
                 cost["calculation_basis"], cost["total_amount"], cost["actual_payer_type"],
                 cost["bearer_mode"], cost["allocation_mode"], cost["customer_share_percent"],
                 cost["shop_share_percent"], cost["customer_share_amount"], cost["shop_share_amount"], cost["notes"]))

    def _totals(self, payload, lines):
        discount = _amount(payload.get("document_discount_minor", 0), "تخفیف کل")
        _transport_costs, freight = self._snapshot_transport_costs(payload)
        calculation = []
        for line in lines:
            pricing_quantity = line.get("sale_weight_value_snapshot") if line.get("price_basis_mode") == "وزن" else line.get("sale_quantity")
            pricing_unit = line.get("sale_weight_unit_name_snapshot") if line.get("price_basis_mode") == "وزن" else line.get("sale_unit_name_snapshot")
            calculation.append({"product_id": line["product_id"], "quantity": line["sale_quantity"],
                                "pricing_quantity": pricing_quantity, "pricing_unit_code": pricing_unit,
                                "unit_price_minor": line["unit_price_minor"],
                                "line_discount_minor": line["line_discount_minor"],
                                "tax_category": line["tax_category"], "vat_rate_snapshot": line["vat_rate_snapshot"]})
        return calculate_sales_invoice(calculation, discount, freight)

    def _insert_lines(self, conn, invoice_id, lines, totals):
        for line, calc in zip(lines, totals["lines"]):
            conn.execute("""INSERT INTO sales_invoice_lines(
                id,invoice_id,line_no,product_id,product_code_snapshot,product_name_snapshot,
                sale_unit_id,sale_unit_name_snapshot,conversion_mode,factor_to_base_snapshot,sale_quantity,
                base_unit_id,base_unit_name_snapshot,base_quantity,sale_weight_value_snapshot,sale_weight_unit_id,
                sale_weight_unit_name_snapshot,price_basis_mode,package_id_snapshot,package_name_snapshot,
                package_type_name_snapshot,package_content_quantity_snapshot,package_content_unit_name_snapshot,
                package_base_quantity_per_package_snapshot,tare_per_package_grams_snapshot,container_count_snapshot,net_weight_kg_snapshot,
                tare_weight_kg_snapshot,gross_weight_kg_snapshot,cargo_mark,unit_price_minor,gross_minor,
                line_discount_minor,document_discount_allocated_minor,net_tax_basis_minor,tax_category,
                vat_rate_snapshot,vat_amount_minor,notes,allocations_json,
                owner_commission_rate_percent,broker_rate_percent
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (line["id"], invoice_id, line["line_no"], line["product_id"], line["product_code_snapshot"],
                 line["product_name_snapshot"], line["sale_unit_id"], line["sale_unit_name_snapshot"],
                 line["conversion_mode"], line["factor_to_base_snapshot"], line["sale_quantity"],
                 line["base_unit_id"], line["base_unit_name_snapshot"], line["base_quantity"],
                 line["sale_weight_value_snapshot"], line["sale_weight_unit_id"], line["sale_weight_unit_name_snapshot"],
                 line["price_basis_mode"], line.get("package_id_snapshot", ""), line.get("package_name_snapshot", ""),
                 line.get("package_type_name_snapshot", ""), line.get("package_content_quantity_snapshot", ""),
                 line.get("package_content_unit_name_snapshot", ""), line.get("package_base_quantity_per_package_snapshot", ""),
                 line.get("tare_per_package_grams_snapshot", ""), line.get("container_count_snapshot", "1"),
                 line.get("net_weight_kg_snapshot", ""), line.get("tare_weight_kg_snapshot", ""), line.get("gross_weight_kg_snapshot", ""),
                 line["cargo_mark"], line["unit_price_minor"], calc["gross_minor"],
                 line["line_discount_minor"], calc["document_discount_allocated_minor"], calc["net_tax_basis_minor"],
                 line["tax_category"], str(line["vat_rate_snapshot"]), calc["vat_amount_minor"], line["notes"],
                 json.dumps(line.get("allocations") or [], ensure_ascii=False),
                 str(line.get("owner_commission_rate_percent") or ""),
                 str(line.get("broker_rate_percent") or "")))

    def _audit(self, conn, doc_type, doc_id, actor, event, details=None, now=None):
        conn.execute("INSERT INTO sales_audit(id,document_type,document_id,occurred_at,actor_user_id,event_type,details_json) VALUES(?,?,?,?,?,?,?)",
                     (_id(), doc_type, str(doc_id), now or _now(), str(actor or ""), str(event),
                      json.dumps(details or {}, ensure_ascii=False)))

    def _next_available_sales_invoice_number(self, conn, on_date, reserved_document_no=None, party_code=None):
        """Return a number not already present in this sales ledger.

        The sequence allocator lives in the catalog database while invoice
        records live in the sales database. After restoring an older backup or
        migrating data, those databases can temporarily be out of sync. Read
        the largest canonical suffix from the authoritative sales ledger and
        advance (never rewind) the shared sequence before allocating.
        """
        date_key = jalali_date_key(on_date)
        party_code = normalize_party_code(party_code)
        prefix = document_number_prefix("sales_invoice", on_date=on_date, party_code=party_code)
        used_rows = conn.execute(
            "SELECT document_no FROM sales_invoices WHERE document_no LIKE ?",
            (prefix + "%",),
        ).fetchall()
        maximum_used = 0
        for row in used_rows:
            existing_no = str(row[0] or "")
            if not existing_no.startswith(prefix):
                continue
            suffix = existing_no[len(prefix):]
            if suffix.isdigit():
                maximum_used = max(maximum_used, int(suffix))

        ledger_maximum = maximum_used
        candidate = str(reserved_document_no or "").strip()
        candidate_is_canonical = False
        candidate_suffix_value = 0
        if candidate.startswith(prefix):
            reserved_suffix = candidate[len(prefix):]
            if reserved_suffix.isdigit() and len(reserved_suffix) >= 4:
                candidate_suffix_value = int(reserved_suffix)
                maximum_used = max(maximum_used, candidate_suffix_value)
                candidate_is_canonical = True

        # Reconcile the separate counter DB with the existing ledger in one
        # operation. Older/fake numbering adapters without this method retain
        # the collision-check fallback below.
        advance_sequence_for_party(
            self.numbering_service, "sales_invoice", party_code=party_code,
            on_date=on_date, minimum_value=maximum_used,
        )

        if candidate_is_canonical and candidate_suffix_value > ledger_maximum and not conn.execute(
            "SELECT 1 FROM sales_invoices WHERE document_no=? LIMIT 1", (candidate,),
        ).fetchone():
            return candidate

        max_attempts = max(3, int(conn.execute("SELECT COUNT(*) FROM sales_invoices").fetchone()[0] or 0) + 2)
        for _attempt in range(max_attempts):
            candidate = next_number_for_party(
                self.numbering_service, "sales_invoice", party_code=party_code, on_date=on_date,
            )
            if not conn.execute(
                "SELECT 1 FROM sales_invoices WHERE document_no=? LIMIT 1", (candidate,),
            ).fetchone():
                return candidate

        raise SalesValidationError(
            "شماره یکتای فاکتور فروش تخصیص داده نشد. شماره‌گذاری را بررسی کنید و دوباره تلاش کنید."
        )

    def _next_available_sales_proforma_number(self, conn, on_date, reserved_document_no=None, party_code=None):
        """Allocate a unique, owner-coded number against the sales-proforma ledger."""
        party_code = normalize_party_code(party_code)
        prefix = document_number_prefix("sales_proforma", on_date=on_date, party_code=party_code)
        rows = conn.execute(
            "SELECT document_no FROM sales_proformas WHERE document_no LIKE ?", (prefix + "%",)
        ).fetchall()
        maximum_used = 0
        for row in rows:
            value = str(row[0] or "")
            if value.startswith(prefix):
                suffix = value[len(prefix):]
                if suffix.isdigit():
                    maximum_used = max(maximum_used, int(suffix))
        ledger_maximum = maximum_used
        candidate = str(reserved_document_no or "").strip()
        candidate_suffix = 0
        if candidate.startswith(prefix):
            raw_suffix = candidate[len(prefix):]
            if raw_suffix.isdigit() and len(raw_suffix) >= 4:
                candidate_suffix = int(raw_suffix)
                maximum_used = max(maximum_used, candidate_suffix)
        advance_sequence_for_party(
            self.numbering_service, "sales_proforma", party_code=party_code,
            on_date=on_date, minimum_value=maximum_used,
        )
        if candidate_suffix > ledger_maximum and not conn.execute(
                "SELECT 1 FROM sales_proformas WHERE document_no=? LIMIT 1", (candidate,)
        ).fetchone():
            return candidate
        max_attempts = max(3, int(conn.execute("SELECT COUNT(*) FROM sales_proformas").fetchone()[0] or 0) + 2)
        for _attempt in range(max_attempts):
            candidate = next_number_for_party(
                self.numbering_service, "sales_proforma", party_code=party_code, on_date=on_date,
            )
            if not conn.execute(
                    "SELECT 1 FROM sales_proformas WHERE document_no=? LIMIT 1", (candidate,)
            ).fetchone():
                return candidate
        raise SalesValidationError("شماره یکتای پیش‌فاکتور فروش تخصیص داده نشد؛ شماره‌گذاری را بررسی کنید.")

    @staticmethod
    def _customer_club_discount_amount(payload):
        payload = dict(payload or {})
        club_amount = _amount(payload.get("customer_club_discount_minor", 0), "اعتبار تخفیف باشگاه")
        document_discount = _amount(payload.get("document_discount_minor", 0), "تخفیف کل")
        if club_amount > document_discount:
            raise SalesValidationError("مبلغ اعتبار تخفیف باشگاه نمی‌تواند از تخفیف کل فاکتور بیشتر باشد.")
        return club_amount

    @staticmethod
    def _customer_club_credit_amount(payload, final_amount_minor=None):
        payload = dict(payload or {})
        amount = _amount(payload.get("customer_club_credit_minor", 0), "اعتبار خرید باشگاه")
        if final_amount_minor is not None and amount > int(final_amount_minor or 0):
            raise SalesValidationError("اعتبار خرید باشگاه نمی‌تواند از مبلغ نهایی فاکتور بیشتر باشد.")
        return amount

    @guard_payload(SalesValidationError)
    def create_draft(self, payload, actor_user_id, reserved_document_no=None, source_proforma_id=None):
        club_discount_minor = self._customer_club_discount_amount(payload)
        header = self._snapshot_header(payload, actor_user_id=actor_user_id)
        lines, _calc = self._snapshot_lines(payload.get("lines") or (), warehouse_id=header["warehouse_id"])
        transport_costs, _freight = self._snapshot_transport_costs(payload)
        totals = self._totals(payload, lines)
        club_credit_minor = self._customer_club_credit_amount(payload, totals["final_amount_minor"])
        broker_terms = self._prepare_broker_terms(payload, totals, actor_user_id, lines=lines)
        now = _now()
        invoice_id = _id()
        with self.database.transaction() as conn:
            # Reconcile the pre-reserved number against the actual sales ledger
            # inside its write transaction. This also protects two open forms
            # trying to save the same number at nearly the same time.
            number = self._next_available_sales_invoice_number(
                conn, header["date_object"], reserved_document_no=reserved_document_no,
                party_code=header.get("party_custom_code", ""),
            )
            conn.execute("""INSERT INTO sales_invoices(
                id,document_no,jalali_date,gregorian_date,customer_party_id,customer_name_snapshot,
                customer_identity_snapshot,warehouse_id,warehouse_name_snapshot,base_currency,status,
                gross_minor,line_discount_minor,document_discount_minor,customer_club_discount_minor,customer_club_credit_minor,
                freight_minor,vat_amount_minor,output_vat_minor,final_amount_minor,notes,inventory_sync_status,created_at,updated_at,
                created_by_user_id,updated_by_user_id,broker_party_id,broker_name_snapshot,broker_rate_percent,
                broker_basis_minor,broker_commission_minor
            ) VALUES(?,?,?,?,?,?,?,?,?,?,'پیش‌نویس',?,?,?,?,?,?,?,?,?,?,'بدون نیاز',?,?,?,?,?,?,?,?,?)""",
                (invoice_id, number, header["jalali_date"], header["gregorian_date"], header["customer_party_id"],
                 header["customer_name_snapshot"], header["customer_identity_snapshot"], header["warehouse_id"],
                 header["warehouse_name_snapshot"], header["base_currency"], totals["gross_minor"],
                 totals["line_discount_minor"], totals["document_discount_minor"], club_discount_minor, club_credit_minor,
                 totals["freight_minor"], totals["vat_amount_minor"], totals["output_vat_minor"], totals["final_amount_minor"],
                 header["notes"], now, now, str(actor_user_id), str(actor_user_id),
                 broker_terms["broker_party_id"], broker_terms["broker_name_snapshot"], broker_terms["broker_rate_percent"],
                 broker_terms["broker_basis_minor"], broker_terms["broker_commission_minor"]))
            self._insert_lines(conn, invoice_id, lines, totals)
            self._insert_transport_costs(conn, invoice_id, transport_costs)
            self._audit(conn, "فاکتور فروش", invoice_id, actor_user_id, "ایجاد پیش‌نویس", {"document_no": number}, now)
            if source_proforma_id:
                cursor = conn.execute("UPDATE sales_proformas SET status='تبدیل‌شده',converted_invoice_id=?,updated_at=?,updated_by_user_id=? WHERE id=? AND status='صادرشده' AND converted_invoice_id IS NULL",
                                      (invoice_id, now, str(actor_user_id), str(source_proforma_id)))
                if cursor.rowcount != 1:
                    raise SalesValidationError("این پیش‌فاکتور هم‌زمان تبدیل شده یا دیگر قابل تبدیل نیست.")
        return self.get_invoice(invoice_id)

    def preview_final_amount(self, payload):
        """Calculate a proposed sales total without persisting or changing stock."""
        _header = self._snapshot_header(payload)
        lines, _calculation = self._snapshot_lines(payload.get("lines") or (), warehouse_id=_header["warehouse_id"])
        return int(self._totals(payload, lines)["final_amount_minor"])

    @guard_document('sales_invoices', 'invoice_id', SalesValidationError)
    def update_draft(self, invoice_id, payload, actor_user_id):
        club_discount_minor = self._customer_club_discount_amount(payload)
        header = self._snapshot_header(payload, actor_user_id=actor_user_id)
        lines, _calc = self._snapshot_lines(payload.get("lines") or (), warehouse_id=header["warehouse_id"])
        # Every draft update archives the currently visible rows by changing their
        # line_no to a negative value.  The editor sends the original row IDs back
        # with its payload, so reusing those IDs would violate the primary-key
        # constraint when inserting the new visible version.  A revised row is a
        # new immutable record: retain old IDs for audit/returns/delivery references
        # and assign fresh IDs to this version before insertion.
        for line in lines:
            line["id"] = _id()
        transport_costs, _freight = self._snapshot_transport_costs(payload)
        totals = self._totals(payload, lines)
        club_credit_minor = self._customer_club_credit_amount(payload, totals["final_amount_minor"])
        existing_header = self.database.connection.execute("SELECT broker_party_id FROM sales_invoices WHERE id=?", (str(invoice_id),)).fetchone()
        old_broker_id = str(existing_header[0] or "") if existing_header else ""
        broker_terms = self._prepare_broker_terms(payload, totals, actor_user_id, existing_broker_id=old_broker_id, lines=lines)
        now = _now()
        with self.database.transaction() as conn:
            row = conn.execute("SELECT * FROM sales_invoices WHERE id=?", (str(invoice_id),)).fetchone()
            if not row or row["status"] != "پیش‌نویس":
                raise SalesValidationError("فقط پیش‌نویس فروش قابل ویرایش است.")
            previous_document_no = str(row["document_no"] or "")
            document_no = previous_document_no
            if not document_number_matches(
                    document_no, "sales_invoice", on_date=header["date_object"],
                    party_code=header.get("party_custom_code", "")):
                document_no = self._next_available_sales_invoice_number(
                    conn, header["date_object"], party_code=header.get("party_custom_code", ""),
                )
            # Archive the current visible rows instead of physically deleting them.
            # Immutable commission entries may reference these rows and must remain valid.
            active_lines = conn.execute(
                "SELECT id FROM sales_invoice_lines WHERE invoice_id=? AND line_no>0 ORDER BY line_no",
                (str(invoice_id),),
            ).fetchall()
            minimum_line_no = int(conn.execute(
                "SELECT COALESCE(MIN(line_no),0) FROM sales_invoice_lines WHERE invoice_id=?",
                (str(invoice_id),),
            ).fetchone()[0] or 0)
            archive_line_no = min(-1, minimum_line_no - 1)
            for offset, old_line in enumerate(active_lines):
                conn.execute("UPDATE sales_invoice_lines SET line_no=? WHERE id=?",
                             (archive_line_no - offset, str(old_line["id"])))
            conn.execute("""UPDATE sales_invoices SET document_no=?,jalali_date=?,gregorian_date=?,customer_party_id=?,
                customer_name_snapshot=?,customer_identity_snapshot=?,warehouse_id=?,warehouse_name_snapshot=?,
                base_currency=?,gross_minor=?,line_discount_minor=?,document_discount_minor=?,customer_club_discount_minor=?,
                customer_club_credit_minor=?,freight_minor=?,vat_amount_minor=?,output_vat_minor=?,final_amount_minor=?,notes=?,updated_at=?,updated_by_user_id=?,
                broker_party_id=?,broker_name_snapshot=?,broker_rate_percent=?,broker_basis_minor=?,broker_commission_minor=?
                WHERE id=? AND status='پیش‌نویس'""",
                (document_no, header["jalali_date"], header["gregorian_date"], header["customer_party_id"],
                 header["customer_name_snapshot"], header["customer_identity_snapshot"], header["warehouse_id"],
                 header["warehouse_name_snapshot"], header["base_currency"], totals["gross_minor"],
                 totals["line_discount_minor"], totals["document_discount_minor"], club_discount_minor, club_credit_minor, totals["freight_minor"],
                 totals["vat_amount_minor"], totals["output_vat_minor"], totals["final_amount_minor"],
                 header["notes"], now, str(actor_user_id), broker_terms["broker_party_id"],
                 broker_terms["broker_name_snapshot"], broker_terms["broker_rate_percent"],
                 broker_terms["broker_basis_minor"], broker_terms["broker_commission_minor"], str(invoice_id)))
            self._insert_lines(conn, invoice_id, lines, totals)
            conn.execute("DELETE FROM sales_transport_costs WHERE invoice_id=?", (str(invoice_id),))
            self._insert_transport_costs(conn, invoice_id, transport_costs)
            audit_details = {"line_count": len(lines), "document_no": document_no}
            if document_no != previous_document_no:
                audit_details["previous_document_no"] = previous_document_no
            self._audit(conn, "فاکتور فروش", invoice_id, actor_user_id, "ویرایش پیش‌نویس", audit_details, now)
        return self.get_invoice(invoice_id)

    @guard_document('sales_invoices', 'invoice_id', SalesValidationError)
    def revise_confirmed_invoice(self, invoice_id, payload, actor_user_id, reason,
                                 allow_commission_revision=False):
        """Version-correct a confirmed sale, or safely resume an interrupted revision."""
        reason = normalize_persian_display(reason or "").strip()
        if len(reason) < 5:
            raise SalesValidationError("علت اصلاح فاکتور قطعی باید حداقل پنج نویسه باشد.")
        existing = self.get_invoice(invoice_id)
        if not existing:
            raise SalesValidationError("فاکتور فروش پیدا نشد؛ فهرست را تازه‌سازی کنید.")
        pending_revision = self.get_pending_confirmed_revision(invoice_id) if existing.get("status") == "پیش‌نویس" else None
        resuming = bool(pending_revision)
        proposed_club_credit = self._customer_club_credit_amount(payload)
        if proposed_club_credit != int(existing.get("customer_club_credit_minor") or 0):
            raise SalesValidationError("در اصلاح نسخهٔ قطعی، مبلغ اعتبار خرید قبلی قابل تغییر نیست؛ ابتدا وضعیت تخصیص اعتبار را تعیین تکلیف کنید.")
        if existing.get("status") != "تأییدشده" and not resuming:
            raise SalesValidationError(
                "این فاکتور قطعی نیست یا اصلاح نیمه‌تمامی برای ادامه ندارد؛ وضعیت فاکتور را تازه‌سازی کنید."
            )
        if self.database.connection.execute(
                "SELECT 1 FROM sales_returns WHERE sales_invoice_id=? LIMIT 1", (str(invoice_id),)).fetchone():
            raise SalesValidationError("برای این فاکتور برگشت از فروش ثبت شده است؛ ویرایش مستقیم مجاز نیست.")
        if self.database.connection.execute(
                "SELECT 1 FROM sales_delivery_notes WHERE sales_invoice_id=? LIMIT 1", (str(invoice_id),)).fetchone():
            raise SalesValidationError("برای این فاکتور حواله تحویل صادر شده است؛ برای حفظ سابقه تحویل، ویرایش مستقیم مجاز نیست.")
        commission_rows = [dict(row) for row in self.database.connection.execute(
            "SELECT * FROM sales_commission_entries WHERE invoice_id=? ORDER BY created_at,id",
            (str(invoice_id),),
        ).fetchall()]
        if commission_rows and not allow_commission_revision:
            raise SalesValidationError("این فاکتور دارای حق‌العمل صاحب بار است؛ ابتدا وضعیت تسویه صاحبان بار را بررسی و مسیر اصلاح حق‌العمل را فعال کنید.")
        commission_adjustments = {}
        if commission_rows:
            for adjustment in self.database.connection.execute(
                    """SELECT invoice_line_id,source_id,reversed_sold_base_quantity,
                              allocated_net_sale_delta_minor,commission_delta_minor,
                              owner_payable_delta_minor,shop_margin_delta_minor
                       FROM sales_commission_revision_adjustments WHERE invoice_id=?""",
                    (str(invoice_id),)).fetchall():
                key = (str(adjustment["invoice_line_id"]), str(adjustment["source_id"]))
                totals = commission_adjustments.setdefault(key, {
                    "sold_qty_delta": Decimal("0"), "allocated_delta": 0,
                    "commission_delta": 0, "payable_delta": 0, "margin_delta": 0,
                })
                totals["sold_qty_delta"] += Decimal(str(adjustment["reversed_sold_base_quantity"] or "0"))
                totals["allocated_delta"] += int(adjustment["allocated_net_sale_delta_minor"] or 0)
                totals["commission_delta"] += int(adjustment["commission_delta_minor"] or 0)
                totals["payable_delta"] += int(adjustment["owner_payable_delta_minor"] or 0)
                totals["margin_delta"] += int(adjustment["shop_margin_delta_minor"] or 0)
        active_commission_rows = []
        for commission in commission_rows:
            prior = commission_adjustments.get((str(commission["invoice_line_id"]), str(commission["source_id"])))
            sold_qty = Decimal(str(commission.get("sold_base_quantity") or "0"))
            allocated = int(commission.get("allocated_net_sale_minor") or 0)
            commission_amount = int(commission.get("commission_amount_minor") or 0)
            payable = int(commission.get("owner_payable_minor") or 0)
            margin = int(commission.get("shop_margin_minor") or 0)
            if prior:
                sold_qty += Decimal(str(prior["sold_qty_delta"] or "0"))
                allocated += int(prior["allocated_delta"] or 0)
                commission_amount += int(prior["commission_delta"] or 0)
                payable += int(prior["payable_delta"] or 0)
                margin += int(prior["margin_delta"] or 0)
            if sold_qty or allocated or commission_amount or payable or margin:
                active_commission_rows.append((commission, sold_qty, allocated,
                                               commission_amount, payable, margin))
        if not resuming:
            # Old versions coupled physical posting to FIFO valuation, so a sale
            # can still have an obsolete pending outbox entry. Retry it through
            # the decoupled path before deciding whether the invoice is safe to
            # revise. Cost-only failures no longer keep this gate locked; genuine
            # physical posting failures still do.
            if existing.get("status") == "تأییدشده" and existing.get("inventory_sync_status") != "ثبت‌شده":
                try:
                    self.sync_pending_inventory(actor_user_id=actor_user_id)
                    existing = self.get_invoice(invoice_id) or existing
                except Exception:
                    # The normal explicit pending gate below emits the actionable
                    # error and keeps the invoice unmodified.
                    pass
            pending = self.database.connection.execute(
                "SELECT COUNT(*) FROM sales_outbox WHERE reference_id=? AND status<>'ثبت‌شده'",
                (str(invoice_id),)).fetchone()[0]
            if pending or existing.get("inventory_sync_status") != "ثبت‌شده":
                raise SalesValidationError("همگام‌سازی خروج موجودی این فاکتور کامل نیست؛ ابتدا همگام‌سازی را تکمیل کنید.")
        revision_header = self._snapshot_header(payload, actor_user_id=actor_user_id)
        normalized_lines, _calc = self._snapshot_lines(
            payload.get("lines") or (), warehouse_id=revision_header["warehouse_id"])
        if not normalized_lines:
            raise SalesValidationError("فاکتور فروش باید دست‌کم یک ردیف کالا داشته باشد.")
        revision_id = pending_revision["revision_id"] if resuming else _id()
        if not resuming:
            old_snapshot = {
                "header": {key: existing.get(key) for key in (
                    "document_no", "jalali_date", "gregorian_date", "customer_party_id", "customer_name_snapshot",
                    "warehouse_id", "warehouse_name_snapshot", "base_currency", "gross_minor", "line_discount_minor",
                    "document_discount_minor", "customer_club_discount_minor", "customer_club_credit_minor",
                    "freight_minor", "vat_amount_minor", "output_vat_minor", "final_amount_minor",
                    "notes", "status")},
                "lines": existing.get("lines", []), "transport_costs": existing.get("transport_costs", []),
                "reason": reason, "revision_id": revision_id,
            }
            outbox = [dict(row) for row in self.database.connection.execute(
                "SELECT * FROM sales_outbox WHERE reference_id=? ORDER BY created_at,id", (str(invoice_id),)).fetchall()]
            if self.inventory_service is not None:
                try:
                    self.inventory_service.reverse_sales_invoice_stock(
                        str(invoice_id), outbox, str(actor_user_id), reason, revision_id,
                    )
                except Exception as exc:
                    raise SalesValidationError(str(exc))
            now = _now()
            with self.database.transaction() as conn:
                row = conn.execute("SELECT status,document_no FROM sales_invoices WHERE id=?", (str(invoice_id),)).fetchone()
                if not row or row["status"] != "تأییدشده":
                    raise SalesValidationError("وضعیت فاکتور تغییر کرده است؛ فهرست را تازه‌سازی کنید.")
                self._audit(conn, "فاکتور فروش", invoice_id, actor_user_id,
                            "ویرایش نسخه قطعی - سابقه پیش از اصلاح", old_snapshot, now)
                for commission, sold_qty, allocated, commission_amount, payable, margin in active_commission_rows:
                    conn.execute("""INSERT INTO sales_commission_revision_adjustments(
                        id,invoice_id,revision_id,invoice_line_id,source_id,owner_party_id,owner_name_snapshot,
                        reversed_sold_base_quantity,allocated_net_sale_delta_minor,commission_delta_minor,
                        owner_payable_delta_minor,shop_margin_delta_minor,currency,reason,created_at,actor_user_id
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (_id(), str(invoice_id), revision_id, str(commission["invoice_line_id"]),
                         str(commission["source_id"]), str(commission.get("owner_party_id") or ""),
                         str(commission.get("owner_name_snapshot") or ""),
                         format(-sold_qty, "f"), -allocated, -commission_amount, -payable, -margin,
                         str(commission.get("currency") or existing.get("base_currency") or "IRT"),
                         reason, now, str(actor_user_id)))
                self._reverse_broker_invoice_entries(conn, invoice_id, "invoice_revision", revision_id,
                                                     str(row["document_no"] or ""), reason, actor_user_id, now)
                conn.execute("UPDATE sales_invoices SET status='پیش‌نویس',inventory_sync_status='بدون نیاز',updated_at=?,updated_by_user_id=? WHERE id=?",
                             (now, str(actor_user_id), str(invoice_id)))
        else:
            current = self.database.connection.execute(
                "SELECT status FROM sales_invoices WHERE id=?", (str(invoice_id),)
            ).fetchone()
            if not current or current["status"] != "پیش‌نویس":
                raise SalesValidationError("وضعیت فاکتور در زمان ادامهٔ اصلاح تغییر کرده است؛ فهرست را تازه‌سازی کنید.")

        updated = self.update_draft(invoice_id, payload, actor_user_id)
        with self.database.transaction() as conn:
            self._audit(conn, "فاکتور فروش", invoice_id, actor_user_id, "اعمال نسخه جدید فاکتور قطعی",
                        {"revision_id": revision_id, "reason": reason,
                         "previous_document_no": existing.get("document_no"),
                         "new_line_count": len(updated.get("lines", [])),
                         "resumed": bool(resuming)}, _now())
        try:
            return self.confirm_invoice(invoice_id, actor_user_id)
        except Exception as exc:
            draft = self.get_invoice(invoice_id)
            if draft is None or draft.get("status") != "پیش‌نویس":
                raise SalesValidationError("اصلاح انجام شد، اما وضعیت نهایی فاکتور نیازمند بررسی است: {}".format(exc))
            draft["revision_warning"] = str(exc)
            with self.database.transaction() as conn:
                self._audit(conn, "فاکتور فروش", invoice_id, actor_user_id,
                            "نسخه اصلاحی به‌صورت پیش‌نویس باقی ماند",
                            {"revision_id": revision_id, "reason": reason, "error": str(exc)}, _now())
            return draft

    def _return_credit_scales(self, invoice):
        """Return per-line money scales after proving line/header reconciliation.

        Some legacy weight-priced invoices retained the base-weight quantity in the
        selected pricing-unit snapshot (e.g. 1000 grams saved as 1000 kilograms).
        For returns, never trust that value blindly: use physical base quantity and
        standard unit factors to identify the exact 1000x case. The corrected line
        totals must reconcile exactly with the immutable invoice header. Ambiguous
        mismatches fail closed instead of creating a new customer-credit error.
        """
        lines = list((invoice or {}).get("lines") or ())
        if not lines:
            raise SalesValidationError("ردیف‌های فاکتور برای تطبیق مبلغ برگشت پیدا نشدند.")
        expected_total = int(invoice.get("final_amount_minor") or 0) - int(invoice.get("freight_minor") or 0)
        observed_total = sum(int(line.get("net_tax_basis_minor") or 0) +
                             int(line.get("vat_amount_minor") or 0) for line in lines)
        scales = {str(line.get("id") or ""): Decimal("1") for line in lines}
        inferred = {}
        for line in lines:
            line_id = str(line.get("id") or "")
            if (not line_id or str(line.get("price_basis_mode") or "") != "وزن"
                    or str(line.get("base_unit_dimension_snapshot") or "") != "وزن"):
                continue
            try:
                saved_weight = Decimal(str(line.get("sale_weight_value_snapshot") or "0"))
                base_quantity = Decimal(str(line.get("base_quantity") or "0"))
            except Exception:
                continue
            if saved_weight <= 0 or base_quantity <= 0:
                continue
            try:
                base_unit = self.catalog_service.get_unit(line.get("base_unit_id"))
                pricing_unit = self.catalog_service.get_unit(line.get("sale_weight_unit_id"))
                base_factor = _weight_unit_factor_to_kg(base_unit)
                pricing_factor = _weight_unit_factor_to_kg(pricing_unit)
            except Exception:
                base_factor = pricing_factor = None
            if base_factor is None or pricing_factor is None or pricing_factor <= 0:
                continue
            physically_expected_weight = base_quantity * base_factor / pricing_factor
            if physically_expected_weight > 0 and saved_weight == physically_expected_weight * Decimal("1000"):
                inferred[line_id] = Decimal("0.001")
        if inferred:
            candidate = dict(scales)
            candidate.update(inferred)
            corrected_total = sum(
                sum(self._scaled_return_amounts(line, candidate[str(line.get("id") or "")]))
                for line in lines
            )
            if corrected_total == expected_total:
                if self.database.connection.execute(
                        "SELECT 1 FROM sales_returns WHERE sales_invoice_id=? LIMIT 1",
                        (str(invoice.get("id") or ""),)).fetchone():
                    raise SalesValidationError(
                        "برای این فاکتور قبلاً برگشت ثبت شده و مبلغ آن با نسخهٔ اصلاحی هم‌مقیاس نیست؛ "
                        "برای جلوگیری از اعتبار تکراری، ابتدا مدیر اصلی باید زنجیرهٔ اشتباه را حذف کند."
                    )
                return candidate
        if observed_total == expected_total:
            return scales
        if expected_total > 0 and observed_total == expected_total * 1000:
            if self.database.connection.execute(
                    "SELECT 1 FROM sales_returns WHERE sales_invoice_id=? LIMIT 1",
                    (str(invoice.get("id") or ""),)).fetchone():
                raise SalesValidationError(
                    "برای این فاکتور قبلاً برگشت ثبت شده و مبلغ آن با نسخهٔ اصلاحی هم‌مقیاس نیست؛ "
                    "برای جلوگیری از اعتبار تکراری، ابتدا مدیر اصلی باید زنجیرهٔ اشتباه را حذف کند."
                )
            return {key: Decimal("0.001") for key in scales}
        raise SalesValidationError(
            "جمع مبالغ ردیف‌های فاکتور با مبلغ سربرگ برابر نیست؛ برگشت از فروش برای جلوگیری از "
            "ثبت اعتبار اشتباه متوقف شد. مبلغ فاکتور و واحد قیمت‌گذاری باید بررسی شود."
        )

    @staticmethod
    def _scaled_return_amounts(original, amount_scale):
        scale = Decimal(str(amount_scale or "1"))
        return (
            SalesService._round_minor(Decimal(int(original.get("net_tax_basis_minor") or 0)) * scale),
            SalesService._round_minor(Decimal(int(original.get("vat_amount_minor") or 0)) * scale),
        )

    def _returned_line_totals(self, sales_line_id):
        rows = self.database.connection.execute(
            """SELECT rl.returned_base_quantity,rl.net_credit_minor,rl.vat_credit_minor,rl.allocations_json
               FROM sales_return_lines rl JOIN sales_returns r ON r.id=rl.return_id
               WHERE rl.sales_line_id=? AND r.status='تأییدشده'""", (str(sales_line_id),)
        ).fetchall()
        quantity = sum((Decimal(str(row["returned_base_quantity"])) for row in rows), Decimal("0"))
        net = sum(int(row["net_credit_minor"]) for row in rows)
        vat = sum(int(row["vat_credit_minor"]) for row in rows)
        by_source = {}
        for row in rows:
            for allocation in json.loads(row["allocations_json"] or "[]"):
                source_id = str(allocation.get("source_id") or "")
                by_source[source_id] = by_source.get(source_id, Decimal("0")) + Decimal(str(allocation.get("base_quantity") or "0"))
        return quantity, net, vat, by_source

    def has_confirmed_delivery_note(self, invoice_id):
        """Return whether an active confirmed handover note exists for an invoice."""
        row = self.database.connection.execute(
            "SELECT 1 FROM sales_delivery_notes WHERE sales_invoice_id=? AND status='قطعی' LIMIT 1",
            (str(invoice_id or ""),),
        ).fetchone()
        return bool(row)

    def _delivered_line_totals(self, sales_line_id, original_allocations=None):
        """Sum physically delivered quantity and source allocations for one invoice line.

        Returns (quantity, per_source_quantity, mapping_complete). A legacy note
        without allocation details can be inferred only when the invoice line has
        exactly one original source; multi-source lines fail closed rather than
        guessing which lot was handed to the customer.
        """
        rows = self.database.connection.execute(
            """SELECT dl.delivered_base_quantity,dl.allocations_json
               FROM sales_delivery_note_lines dl
               JOIN sales_delivery_notes dn ON dn.id=dl.delivery_note_id
               WHERE dl.sales_line_id=? AND dn.status='قطعی'""",
            (str(sales_line_id),),
        ).fetchall()
        total = Decimal("0")
        by_source = {}
        mapping_complete = True
        normalized_originals = list(original_allocations or ())
        for row in rows:
            try:
                quantity = Decimal(str(row["delivered_base_quantity"] or "0"))
            except (InvalidOperation, TypeError, ValueError, KeyError, IndexError):
                mapping_complete = False
                continue
            if quantity <= 0:
                continue
            total += quantity
            try:
                raw_allocations = json.loads(row["allocations_json"] or "[]")
            except (TypeError, ValueError):
                raw_allocations = []
                mapping_complete = False
            allocations = raw_allocations if isinstance(raw_allocations, list) else []
            if allocations:
                allocated_total = Decimal("0")
                parsed = []
                for allocation in allocations:
                    if not isinstance(allocation, dict) or not str(allocation.get("source_id") or "").strip():
                        mapping_complete = False
                        continue
                    try:
                        part = Decimal(str(allocation.get("base_quantity") or "0"))
                    except (InvalidOperation, TypeError, ValueError):
                        mapping_complete = False
                        continue
                    if part <= 0:
                        mapping_complete = False
                        continue
                    parsed.append((str(allocation["source_id"]), part))
                    allocated_total += part
                if allocated_total != quantity:
                    mapping_complete = False
                for source_id, part in parsed:
                    by_source[source_id] = by_source.get(source_id, Decimal("0")) + part
            elif len(normalized_originals) == 1:
                source_id = str(normalized_originals[0].get("source_id") or "")
                if source_id:
                    by_source[source_id] = by_source.get(source_id, Decimal("0")) + quantity
                else:
                    mapping_complete = False
            else:
                mapping_complete = False
        if total > 0 and mapping_complete:
            mapped_total = sum(by_source.values(), Decimal("0"))
            if mapped_total != total:
                mapping_complete = False
        return total, by_source, mapping_complete

    def get_returnable_lines(self, invoice_id):
        invoice = self.get_invoice(invoice_id)
        if not invoice or invoice.get("status") != "تأییدشده":
            return []
        # A confirmed invoice is not return-eligible until the actual handover
        # has been documented. This guard is mirrored in create_return().
        if not self.has_confirmed_delivery_note(invoice_id):
            return []
        result = []
        for line in invoice.get("lines", ()):
            original_allocations = list(line.get("allocations") or ())
            delivered_qty, delivered_by_source, source_mapping_ready = self._delivered_line_totals(
                line["id"], original_allocations,
            )
            prior_qty, prior_net, prior_vat, by_source = self._returned_line_totals(line["id"])
            base_qty = Decimal(str(line.get("base_quantity") or "0"))
            returnable_basis = min(base_qty, delivered_qty)
            remaining = max(Decimal("0"), returnable_basis - prior_qty)
            item = dict(line)
            source_balances = []
            if source_mapping_ready:
                for allocation in original_allocations:
                    source_id = str(allocation.get("source_id") or "")
                    original_source_qty = Decimal(str(allocation.get("base_quantity") or "0"))
                    delivered_source_qty = min(
                        original_source_qty, delivered_by_source.get(source_id, Decimal("0")),
                    )
                    source_remaining = max(
                        Decimal("0"), delivered_source_qty - by_source.get(source_id, Decimal("0")),
                    )
                    if source_remaining > 0:
                        source_balances.append({
                            "source_id": source_id,
                            "base_quantity": _decimal_text(source_remaining),
                            "cargo_mark_snapshot": allocation.get("cargo_mark_snapshot", ""),
                            "owner_name_snapshot": allocation.get("owner_name_snapshot", ""),
                            "source_document_no_snapshot": allocation.get("source_document_no_snapshot", ""),
                            "source_type_snapshot": allocation.get("source_type_snapshot", ""),
                        })
            item.update({
                "delivered_base_quantity_before": _decimal_text(delivered_qty),
                "return_source_allocation_ready": bool(source_mapping_ready),
                "returned_base_quantity_before": _decimal_text(prior_qty),
                "remaining_base_quantity": _decimal_text(remaining),
                "remaining_sale_quantity": _decimal_text(
                    Decimal(str(line.get("sale_quantity") or "0")) * remaining / base_qty
                ) if base_qty else "0",
                "returned_net_credit_before": prior_net,
                "returned_vat_credit_before": prior_vat,
                "returned_by_source": {key: _decimal_text(value) for key, value in by_source.items()},
                "remaining_by_source": source_balances,
            })
            result.append(item)
        return result

    def create_return(self, invoice_id, payload, actor_user_id):
        """Create an immutable sales return and queue stock restoration per source.

        Returned quantities are entered in the product base unit to avoid guessing
        variable-pack weights. Source allocations preserve owner, consignment and
        cargo-mark provenance. Commission accruals are reversed via an append-only
        adjustment ledger; no historical invoice or commission row is edited.
        """
        reason = normalize_persian_display((payload or {}).get("reason") or "").strip()
        if len(reason) < 3:
            raise SalesValidationError("علت برگشت از فروش باید حداقل سه نویسه باشد.")
        invoice = self.get_invoice(invoice_id)
        if not invoice or invoice.get("status") != "تأییدشده":
            raise SalesValidationError("برگشت فقط از فاکتور فروش قطعی امکان‌پذیر است.")
        if not self.has_confirmed_delivery_note(invoice_id):
            raise SalesValidationError(
                "تا زمانی که حواله خروج/تحویل این فاکتور صادر نشده باشد، ثبت برگشت از فروش مجاز نیست. "
                "ابتدا حواله تحویل را ثبت کنید."
            )
        self.sync_pending_inventory(actor_user_id=actor_user_id)
        invoice = self.get_invoice(invoice_id)
        if invoice.get("inventory_sync_status") != "ثبت‌شده":
            raise SalesValidationError("ثبت خروج موجودی فاکتور اصلی کامل نشده است؛ ابتدا همگام‌سازی موجودی را انجام دهید.")
        return_credit_scales = self._return_credit_scales(invoice)
        requested = list((payload or {}).get("lines") or ())
        if not requested:
            raise SalesValidationError("حداقل یک ردیف برای برگشت انتخاب کنید.")
        originals = {str(line["id"]): line for line in invoice.get("lines", ())}
        prepared, requested_by_line = [], {}
        requested_line_ids = set()
        net_total = vat_total = customer_total = 0
        today = datetime.now().astimezone().date()
        jy, jm, jd = gregorian_to_jalali_parts(today)
        jalali_date = "{:04d}/{:02d}/{:02d}".format(jy, jm, jd)
        return_no = self.numbering_service.next_number("sales_return", on_date=today)
        return_id, now = _id(), _now()

        for item in requested:
            sales_line_id = str(item.get("sales_line_id") or "")
            original = originals.get(sales_line_id)
            if not original:
                raise SalesValidationError("یکی از ردیف‌های برگشت متعلق به فاکتور اصلی نیست.")
            if sales_line_id in requested_line_ids:
                raise SalesValidationError("هر ردیف فاکتور در یک سند برگشت فقط یک بار انتخاب شود؛ مقدارها را با هم جمع کنید.")
            requested_line_ids.add(sales_line_id)
            qty = _decimal(item.get("returned_base_quantity"), "مقدار برگشتی به واحد پایه", positive=True)
            prior_qty, prior_net, prior_vat, prior_by_source = self._returned_line_totals(sales_line_id)
            already_requested = requested_by_line.get(sales_line_id, Decimal("0"))
            original_base = Decimal(str(original.get("base_quantity") or "0"))
            original_allocations = list(original.get("allocations") or ())
            delivered_qty, delivered_by_source, source_mapping_ready = self._delivered_line_totals(
                sales_line_id, original_allocations,
            )
            if delivered_qty <= 0:
                raise SalesValidationError("برای این ردیف هیچ مقدار تحویل‌شده‌ای در حواله خروج ثبت نشده است.")
            if not source_mapping_ready:
                raise SalesValidationError(
                    "تخصیص منبع در حوالهٔ تحویل قبلی کامل نیست؛ پیش از برگشت باید منبع دقیق بار بررسی شود."
                )
            remaining = min(original_base, delivered_qty) - prior_qty - already_requested
            if qty > remaining:
                raise SalesValidationError(
                    "مقدار برگشتی از مقدار تحویل‌شده و برگشت‌نخوردهٔ حواله بیشتر است. "
                    "ابتدا حوالهٔ تحویل و مقدار واقعی تحویل را بررسی کنید."
                )
            stock_state = str(item.get("stock_state") or "قرنطینه").strip()
            supplied = list(item.get("allocations") or ())
            if stock_state not in RETURN_STOCK_STATES and not (stock_state == "ترکیبی" and supplied):
                raise SalesValidationError("وضعیت کالای برگشتی باید قابل برداشت، قرنطینه یا ضایعات باشد.")
            if not original_allocations:
                raise SalesValidationError("تخصیص منبع ردیف فاکتور اصلی موجود نیست؛ امکان ردیابی برگشت فراهم نیست.")
            allocations = []
            if supplied:
                for raw in supplied:
                    source_id = str(raw.get("source_id") or "")
                    source_original = next((a for a in original_allocations if str(a.get("source_id")) == source_id), None)
                    if not source_original:
                        raise SalesValidationError("منبع انتخابی در تخصیص فاکتور اصلی این ردیف پیدا نشد.")
                    raw_state = str(raw.get("stock_state") or "").strip()
                    if not raw_state:
                        if stock_state == "ترکیبی":
                            raise SalesValidationError("برای هر مقدار برگشتی، وضعیت انبار همان تخصیص را مشخص کنید.")
                        raw_state = stock_state
                    if raw_state not in RETURN_STOCK_STATES:
                        raise SalesValidationError("وضعیت هر مقدار برگشتی باید قابل برداشت، قرنطینه یا ضایعات باشد.")
                    alloc_qty = _decimal(raw.get("base_quantity"), "مقدار تخصیص برگشت", positive=True)
                    source_original_qty = Decimal(str(source_original.get("base_quantity") or "0"))
                    source_delivered_qty = min(source_original_qty, delivered_by_source.get(source_id, Decimal("0")))
                    source_prior = prior_by_source.get(source_id, Decimal("0"))
                    already_source = sum((Decimal(str(a.get("base_quantity") or "0"))
                                          for a in allocations if str(a.get("source_id")) == source_id), Decimal("0"))
                    if alloc_qty + source_prior + already_source > source_delivered_qty:
                        raise SalesValidationError(
                            "مقدار برگشت از سهم تحویل‌شدهٔ این منبع/محموله بیشتر است."
                        )
                    warehouse_id = str(raw.get("warehouse_id") or invoice["warehouse_id"])
                    warehouse = self.catalog_service.get_warehouse(warehouse_id)
                    if not warehouse or not warehouse.get("is_active"):
                        raise SalesValidationError("انبار دریافت کالای برگشتی فعال نیست.")
                    allocations.append({
                        "source_id": source_id, "base_quantity": _decimal_text(alloc_qty),
                        "warehouse_id": warehouse_id, "warehouse_name": warehouse["name"],
                        "source_type_snapshot": source_original.get("source_type_snapshot", ""),
                        "owner_party_id_snapshot": source_original.get("owner_party_id_snapshot", ""),
                        "owner_name_snapshot": source_original.get("owner_name_snapshot", ""),
                        "cargo_mark_snapshot": source_original.get("cargo_mark_snapshot", ""),
                        "source_document_no_snapshot": source_original.get("source_document_no_snapshot", ""),
                        "stock_state": raw_state,
                    })
            else:
                if len(original_allocations) != 1:
                    raise SalesValidationError("این ردیف از چند محموله/منبع تشکیل شده است؛ تخصیص مقدار برگشتی به منبع دقیق الزامی است.")
                need = qty
                for source_original in original_allocations:
                    source_id = str(source_original.get("source_id") or "")
                    source_original_qty = Decimal(str(source_original.get("base_quantity") or "0"))
                    source_delivered_qty = min(source_original_qty, delivered_by_source.get(source_id, Decimal("0")))
                    available_for_source = max(
                        Decimal("0"), source_delivered_qty - prior_by_source.get(source_id, Decimal("0")),
                    )
                    take = min(need, available_for_source)
                    if take <= 0:
                        continue
                    warehouse_id = str(invoice["warehouse_id"])
                    warehouse = self.catalog_service.get_warehouse(warehouse_id)
                    allocations.append({
                        "source_id": source_id, "base_quantity": _decimal_text(take),
                        "warehouse_id": warehouse_id, "warehouse_name": warehouse["name"],
                        "source_type_snapshot": source_original.get("source_type_snapshot", ""),
                        "owner_party_id_snapshot": source_original.get("owner_party_id_snapshot", ""),
                        "owner_name_snapshot": source_original.get("owner_name_snapshot", ""),
                        "cargo_mark_snapshot": source_original.get("cargo_mark_snapshot", ""),
                        "source_document_no_snapshot": source_original.get("source_document_no_snapshot", ""),
                        "stock_state": stock_state,
                    })
                    need -= take
                    if need <= 0:
                        break
                if need > 0:
                    raise SalesValidationError("مقدار برگشت بین منابع اصلی فاکتور قابل تخصیص نیست.")
            allocated_total = sum((Decimal(str(a["base_quantity"])) for a in allocations), Decimal("0"))
            if allocated_total != qty:
                raise SalesValidationError("جمع تخصیص منابع برگشتی باید دقیقاً با مقدار برگشتی برابر باشد.")
            if not allocations:
                raise SalesValidationError("برای برگشت، منبع موجودی قابل ردیابی پیدا نشد.")

            # STAGE564_RETURN_WASTE_DESTINATION
            # Enforce the physical destination at the service boundary, regardless of UI branch.
            waste_allocations = [allocation for allocation in allocations
                                 if str(allocation.get("stock_state") or stock_state).strip() == "ضایعات"]
            if waste_allocations:
                waste_warehouse = self.catalog_service.ensure_system_waste_warehouse(actor_user_id)
                if not isinstance(waste_warehouse, dict) or not waste_warehouse.get("id") or not waste_warehouse.get("name"):
                    raise SalesValidationError("انبار سیستمی ضایعات برای ثبت برگشت در دسترس نیست.")
                if not waste_warehouse.get("is_active", 1):
                    raise SalesValidationError("انبار سیستمی ضایعات غیرفعال است؛ برگشت ثبت نشد.")
                for waste_allocation in waste_allocations:
                    waste_allocation["warehouse_id"] = str(waste_warehouse["id"])
                    waste_allocation["warehouse_name"] = str(waste_warehouse["name"])

            ratio = qty / original_base
            amount_scale = return_credit_scales.get(sales_line_id, Decimal("1"))
            corrected_original_net, corrected_original_vat = self._scaled_return_amounts(original, amount_scale)
            if qty == remaining and already_requested == 0:
                net_credit = corrected_original_net - prior_net
                vat_credit = corrected_original_vat - prior_vat
            else:
                net_credit = self._round_minor(Decimal(corrected_original_net) * ratio)
                vat_credit = self._round_minor(Decimal(corrected_original_vat) * ratio)
            # If this is the last part, use the correctly scaled residual. This
            # keeps all partial return credits from exceeding the verified invoice.
            if qty == remaining:
                net_credit = corrected_original_net - prior_net
                vat_credit = corrected_original_vat - prior_vat
            sale_qty = Decimal(str(original["sale_quantity"])) * ratio
            weight_value = ""
            if original.get("sale_weight_value_snapshot"):
                weight_value = _decimal_text(Decimal(str(original["sale_weight_value_snapshot"])) * ratio)
            base_unit_dimension = original.get("base_unit_dimension_snapshot", "")
            weight_unit = original.get("sale_weight_unit_name_snapshot") or (
                original.get("base_unit_name_snapshot", "") if base_unit_dimension == "وزن" else "")
            state_values = {str(allocation.get("stock_state") or stock_state) for allocation in allocations}
            if not state_values or not state_values.issubset(set(RETURN_STOCK_STATES)):
                raise SalesValidationError("وضعیت ثبت‌شده برای مقدار برگشتی معتبر نیست.")
            stock_state = next(iter(state_values)) if len(state_values) == 1 else "ترکیبی"
            line_id = _id()
            line = {
                "id": line_id, "sales_line_id": sales_line_id,
                "product_id": original["product_id"], "product_name_snapshot": original["product_name_snapshot"],
                "returned_base_quantity": _decimal_text(qty),
                "base_unit_name_snapshot": original["base_unit_name_snapshot"],
                "returned_sale_quantity": _decimal_text(sale_qty),
                "sale_unit_name_snapshot": original["sale_unit_name_snapshot"],
                "returned_weight_value_snapshot": weight_value,
                "weight_unit_name_snapshot": weight_unit,
                "stock_state": stock_state, "tax_category": original.get("tax_category", "taxable"),
                "net_credit_minor": net_credit, "vat_credit_minor": vat_credit,
                "customer_credit_minor": net_credit + vat_credit,
                "allocations": allocations,
            }
            prepared.append(line)
            requested_by_line[sales_line_id] = already_requested + qty
            net_total += net_credit
            vat_total += vat_credit
            customer_total += net_credit + vat_credit

        with self.database.transaction() as conn:
            conn.execute("""INSERT INTO sales_returns(
                id,document_no,jalali_date,gregorian_date,sales_invoice_id,sales_document_no_snapshot,
                customer_party_id,customer_name_snapshot,warehouse_id,warehouse_name_snapshot,base_currency,
                status,net_credit_minor,vat_credit_minor,customer_credit_minor,reason,
                inventory_sync_status,created_at,created_by_user_id
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,'تأییدشده',?,?,?,?,'در انتظار ثبت',?,?)""",
                (return_id, return_no, jalali_date, today.isoformat(), invoice["id"], invoice["document_no"],
                 invoice["customer_party_id"], invoice["customer_name_snapshot"], invoice["warehouse_id"],
                 invoice["warehouse_name_snapshot"], invoice["base_currency"], net_total, vat_total,
                 customer_total, reason, now, str(actor_user_id)))
            for line in prepared:
                conn.execute("""INSERT INTO sales_return_lines(
                    id,return_id,sales_line_id,product_id,product_name_snapshot,returned_base_quantity,
                    base_unit_name_snapshot,returned_sale_quantity,sale_unit_name_snapshot,
                    returned_weight_value_snapshot,weight_unit_name_snapshot,stock_state,tax_category,
                    net_credit_minor,vat_credit_minor,customer_credit_minor,allocations_json
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (line["id"], return_id, line["sales_line_id"], line["product_id"], line["product_name_snapshot"],
                     line["returned_base_quantity"], line["base_unit_name_snapshot"], line["returned_sale_quantity"],
                     line["sale_unit_name_snapshot"], line["returned_weight_value_snapshot"],
                     line["weight_unit_name_snapshot"], line["stock_state"], line["tax_category"],
                     line["net_credit_minor"], line["vat_credit_minor"], line["customer_credit_minor"],
                     json.dumps(line["allocations"], ensure_ascii=False)))
                # Inventory is restored once for every source+disposition allocation,
                # while financial commission reversals are aggregated once per source.
                # A single returned quantity can be split between usable/quarantine/waste
                # without duplicating owner-commission reversals.
                allocation_credit_parts = []
                qty_left = Decimal(line["returned_base_quantity"])
                credit_left = int(line["net_credit_minor"])
                source_groups = {}
                for index, allocation in enumerate(line["allocations"]):
                    allocation_qty = Decimal(allocation["base_quantity"])
                    part_credit = credit_left if index == len(line["allocations"]) - 1 else self._round_minor(
                        Decimal(int(line["net_credit_minor"])) * allocation_qty / qty_left
                    )
                    part_credit = min(credit_left, max(0, part_credit))
                    credit_left -= part_credit
                    allocation_credit_parts.append((allocation, part_credit))
                    source_id = str(allocation["source_id"])
                    group = source_groups.setdefault(source_id, {
                        "allocation": allocation, "quantity": Decimal("0"), "net_credit_minor": 0,
                    })
                    group["quantity"] += allocation_qty
                    group["net_credit_minor"] += part_credit
                    now_inner = _now()
                    outbox_id = _id()
                    event_payload = {
                        "source_id": source_id, "warehouse_id": allocation["warehouse_id"],
                        "warehouse_name": allocation["warehouse_name"], "base_quantity": allocation["base_quantity"],
                        "sales_return_no": return_no, "sales_no": invoice["document_no"],
                        "sales_line_id": line["sales_line_id"], "customer_party_id": invoice["customer_party_id"],
                        "customer_name": invoice["customer_name_snapshot"],
                        "stock_state": allocation.get("stock_state") or line["stock_state"],
                        "reason": reason, "actor_user_id": str(actor_user_id),
                    }
                    conn.execute("""INSERT INTO sales_return_outbox(
                        id,event_type,reference_id,reference_line_id,payload_json,status,created_at
                    ) VALUES(?,'برگشت فروش',?,?,?,'در انتظار',?)""",
                        (outbox_id, return_id, line["id"], json.dumps(event_payload, ensure_ascii=False), now_inner))

                for source_id, group in source_groups.items():
                    allocation = group["allocation"]
                    allocation_qty = group["quantity"]
                    part_credit = int(group["net_credit_minor"])
                    commission = conn.execute(
                        "SELECT * FROM sales_commission_entries WHERE invoice_line_id=? AND source_id=?",
                        (line["sales_line_id"], source_id),
                    ).fetchone()
                    if commission:
                        sold_for_source = Decimal(str(commission["sold_base_quantity"]))
                        prior_adjustment_rows = conn.execute(
                            """SELECT returned_base_quantity,commission_reversal_minor,
                                      owner_payable_reversal_minor,shop_margin_reversal_minor
                               FROM sales_return_commission_adjustments
                               WHERE sales_line_id=? AND source_id=?""",
                            (line["sales_line_id"], source_id),
                        ).fetchall()
                        prior_returned_qty = sum((Decimal(str(item[0] or "0")) for item in prior_adjustment_rows), Decimal("0"))
                        prior_commission_reversal = sum(int(item[1] or 0) for item in prior_adjustment_rows)
                        prior_owner_reversal = sum(int(item[2] or 0) for item in prior_adjustment_rows)
                        prior_margin_reversal = sum(int(item[3] or 0) for item in prior_adjustment_rows)
                        cumulative_qty = prior_returned_qty + allocation_qty
                        cumulative_ratio = min(Decimal("1"), cumulative_qty / sold_for_source) if sold_for_source else Decimal("0")
                        target_commission_reversal = -self._round_minor(Decimal(int(commission["commission_amount_minor"])) * cumulative_ratio)
                        target_owner_reversal = -self._round_minor(Decimal(int(commission["owner_payable_minor"])) * cumulative_ratio)
                        target_margin_reversal = -self._round_minor(Decimal(int(commission["shop_margin_minor"])) * cumulative_ratio)
                        commission_reversal = target_commission_reversal - prior_commission_reversal
                        owner_reversal = target_owner_reversal - prior_owner_reversal
                        margin_reversal = target_margin_reversal - prior_margin_reversal
                        conn.execute("""INSERT INTO sales_return_commission_adjustments(
                            id,return_id,return_line_id,sales_line_id,source_id,owner_party_id,owner_name_snapshot,
                            cargo_mark_snapshot,returned_base_quantity,net_credit_minor,commission_reversal_minor,
                            owner_payable_reversal_minor,shop_margin_reversal_minor,currency,created_at,actor_user_id
                        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                            (_id(), return_id, line["id"], line["sales_line_id"], source_id,
                             commission["owner_party_id"], commission["owner_name_snapshot"],
                             commission["cargo_mark_snapshot"], _decimal_text(allocation_qty), part_credit,
                             commission_reversal, owner_reversal, margin_reversal, invoice["base_currency"],
                             _now(), str(actor_user_id)))
            returned_bases = {str(item.get("sales_line_id") or ""): int(item.get("net_credit_minor") or 0)
                              for item in prepared}
            broker_scale = (next(iter(set(return_credit_scales.values())))
                            if len(set(return_credit_scales.values())) == 1 else Decimal("1"))
            self._adjust_broker_for_return(conn, invoice["id"], return_id, return_no, net_total,
                                           reason, actor_user_id, now, line_bases=returned_bases,
                                           amount_scale=broker_scale,
                                           line_amount_scales=return_credit_scales)
            self._audit(conn, "برگشت از فروش", return_id, actor_user_id, "ثبت برگشت قطعی", {
                "document_no": return_no, "sales_document_no": invoice["document_no"], "reason": reason,
                "net_credit_minor": net_total, "vat_credit_minor": vat_total,
                "customer_credit_minor": customer_total,
                "amount_scale_corrections": {key: str(value) for key, value in return_credit_scales.items()
                                              if value != Decimal("1")},
            }, now)
        self.sync_pending_inventory(actor_user_id=actor_user_id)
        try:
            self.sync_broker_accounting_outbox(actor_user_id)
        except Exception:
            pass
        return self.get_return(return_id)

    def _sync_return_event(self, event, actor_user_id=None):
        payload = json.loads(event["payload_json"])
        result = self.inventory_service.return_sale_quantity(
            payload["source_id"], payload["warehouse_id"], payload["warehouse_name"],
            payload["base_quantity"], payload["sales_return_no"], payload["sales_no"],
            payload["sales_line_id"], payload["customer_party_id"], payload["customer_name"],
            actor_user_id or payload.get("actor_user_id", "system"),
            stock_state=payload.get("stock_state", "قرنطینه"), reason=payload.get("reason", "برگشت مشتری"),
            idempotency_key=event["id"],
        )
        with self.database.transaction() as conn:
            conn.execute("UPDATE sales_return_outbox SET status='ثبت‌شده',attempts=attempts+1,last_error='',processed_at=? WHERE id=?",
                         (_now(), event["id"]))
            pending = conn.execute("SELECT COUNT(*) FROM sales_return_outbox WHERE reference_id=? AND status<>'ثبت‌شده'",
                                   (str(event["reference_id"]),)).fetchone()[0]
            conn.execute("UPDATE sales_returns SET inventory_sync_status=? WHERE id=?",
                         ("ثبت‌شده" if pending == 0 else "در انتظار ثبت", str(event["reference_id"])))
        return result

    def retry_return_inventory_sync(self, return_id, actor_user_id="system"):
        """Retry stock restoration for one sales return only.

        This keeps a return register responsive and avoids retrying unrelated
        invoice/valuation work just because the user opened the return list.
        Idempotency keys on the outbox make retries safe after interruptions.
        """
        events = self.database.connection.execute(
            "SELECT * FROM sales_return_outbox WHERE reference_id=? AND status<>'ثبت‌شده' ORDER BY created_at,id",
            (str(return_id),),
        ).fetchall()
        processed, failed = 0, []
        for event in events:
            try:
                self._sync_return_event(event, actor_user_id)
                processed += 1
            except Exception as exc:
                message = normalize_persian_display(str(exc))[:500]
                with self.database.transaction() as conn:
                    conn.execute("UPDATE sales_return_outbox SET attempts=attempts+1,last_error=? WHERE id=?",
                                 (message, event["id"]))
                    pending = conn.execute(
                        "SELECT COUNT(*) FROM sales_return_outbox WHERE reference_id=? AND status<>'ثبت‌شده'",
                        (str(return_id),),
                    ).fetchone()[0]
                    conn.execute("UPDATE sales_returns SET inventory_sync_status=? WHERE id=?",
                                 ("در انتظار ثبت" if pending else "ثبت‌شده", str(return_id)))
                failed.append({"event_id": event["id"], "error": message})
        return {"processed": processed, "failed": failed}

    def _get_return(self, return_id):
        row = self.database.connection.execute("SELECT * FROM sales_returns WHERE id=?", (str(return_id),)).fetchone()
        if not row:
            return None
        item = dict(row)
        item["lines"] = []
        for line_row in self.database.connection.execute(
            "SELECT * FROM sales_return_lines WHERE return_id=? ORDER BY rowid", (str(return_id),)
        ).fetchall():
            line = dict(line_row)
            line["allocations"] = json.loads(line.pop("allocations_json", "[]") or "[]")
            legacy_state = str(line.get("stock_state") or "قرنطینه")
            for allocation in line["allocations"]:
                if not allocation.get("stock_state"):
                    allocation["stock_state"] = legacy_state if legacy_state in RETURN_STOCK_STATES else "قرنطینه"
            line["disposition_summary"] = return_stock_state_summary(
                line["allocations"], legacy_state, line.get("base_unit_name_snapshot", ""))
            line["returned_quantity"] = line.get("returned_sale_quantity", "0")
            line["base_quantity"] = line.get("returned_base_quantity", "0")
            line["weight_unit_name_snapshot"] = line.get("weight_unit_name_snapshot", "")
            item["lines"].append(line)
        return item

    def get_return(self, return_id):
        return self._get_return(return_id)

    def list_returns(self, search=""):
        rows = [dict(row) for row in self.database.connection.execute(
            "SELECT * FROM sales_returns ORDER BY gregorian_date DESC,created_at DESC,document_no DESC"
        ).fetchall()]
        for item in rows:
            sync_counts = self.database.connection.execute(
                "SELECT COUNT(*) AS total, SUM(CASE WHEN status<>'ثبت‌شده' THEN 1 ELSE 0 END) AS pending "
                "FROM sales_return_outbox WHERE reference_id=?", (str(item.get("id") or ""),)
            ).fetchone()
            total = int((sync_counts["total"] if sync_counts else 0) or 0)
            pending = int((sync_counts["pending"] if sync_counts else 0) or 0)
            if total and pending == 0 and item.get("inventory_sync_status") != "ثبت‌شده":
                with self.database.transaction() as conn:
                    conn.execute("UPDATE sales_returns SET inventory_sync_status='ثبت‌شده' WHERE id=?",
                                 (str(item["id"]),))
                item["inventory_sync_status"] = "ثبت‌شده"
            error_row = self.database.connection.execute(
                "SELECT last_error FROM sales_return_outbox WHERE reference_id=? AND status<>'ثبت‌شده' "
                "AND COALESCE(last_error,'')<>'' ORDER BY attempts DESC,created_at DESC LIMIT 1",
                (str(item.get("id") or ""),),
            ).fetchone()
            item["inventory_sync_error"] = str(error_row[0] or "") if error_row else ""
            if str(item.get("inventory_sync_status") or "") in ("در انتظار ثبت", "در انتظار ثبت (نیازمند بررسی)") and not total:
                if not item["inventory_sync_error"]:
                    item["inventory_sync_error"] = "رویداد ثبت موجودی برای این برگشت فروش پیدا نشد."
                item["inventory_sync_status"] = "در انتظار ثبت (نیازمند بررسی)"
        if str(search or "").strip():
            filtered = []
            for row in rows:
                lines = self.database.connection.execute(
                    "SELECT product_name_snapshot,base_unit_name_snapshot FROM sales_return_lines WHERE return_id=?",
                    (str(row["id"]),),
                ).fetchall()
                values = [value for line in lines for value in tuple(line)]
                if search_matches(search, row.get("document_no"), row.get("sales_document_no_snapshot"),
                                  row.get("customer_name_snapshot"), row.get("reason"), row.get("jalali_date"), *values):
                    filtered.append(row)
            rows = filtered
        return rows

    def _is_fully_cash_settled_sales_invoice(self, invoice_id):
        """Return true only when a confirmed sale is fully settled by posted cash.

        This intentionally mirrors the delivery-tracking rule: ownership of the
        stock (store vs. consignment) is irrelevant, but the receipt must be
        posted, allocated to this invoice, use the cash method, and leave the
        accounting open balance at zero. Missing accounting evidence is treated
        conservatively as not settled.
        """
        accounting = getattr(self, "accounting_service", None)
        database = getattr(accounting, "database", None) if accounting is not None else None
        connection = getattr(database, "connection", None) if database is not None else None
        open_balances = getattr(accounting, "get_open_document_balances", None)
        if connection is None or not callable(open_balances):
            return False
        invoice_id = str(invoice_id or "").strip()
        if not invoice_id:
            return False
        try:
            invoice = self.database.connection.execute(
                "SELECT status,is_deleted,final_amount_minor FROM sales_invoices WHERE id=?",
                (invoice_id,),
            ).fetchone()
            if not invoice or str(invoice["status"] or "") != "تأییدشده" or int(invoice["is_deleted"] or 0):
                return False
            source = connection.execute(
                "SELECT currency_code,original_amount_minor FROM accounting_source_documents "
                "WHERE document_type='sales_invoice' AND document_id=? LIMIT 1",
                (invoice_id,),
            ).fetchone()
            if not source:
                return False
            currency = str(source["currency_code"] or "")
            amount = int(source["original_amount_minor"] or 0)
            if amount <= 0:
                return False
            cash = connection.execute(
                "SELECT COALESCE(SUM(a.amount_minor),0) FROM cash_transaction_allocations a "
                "JOIN cash_transactions t ON t.id=a.transaction_id "
                "WHERE a.allocation_type='sales_invoice' AND a.document_id=? AND a.currency_code=? "
                "AND t.transaction_type='receipt' AND t.status='posted' AND t.method_code='cash'",
                (invoice_id, currency),
            ).fetchone()
            if int(cash[0] or 0) < amount:
                return False
            balances = open_balances("sales_invoice", [invoice_id], currency)
            return int((balances or {}).get(invoice_id, 1) or 0) == 0
        except Exception:
            return False

    def _fully_returned_sales_invoice_ids(self, invoice_ids):
        """Identify fully returned sales invoices without deleting audit history."""
        ids = list(dict.fromkeys(str(value or "").strip() for value in (invoice_ids or ())
                                 if str(value or "").strip()))
        if not ids:
            return set()
        line_rows = []
        returned_by_line = {}
        for offset in range(0, len(ids), 400):
            chunk = ids[offset:offset + 400]
            placeholders = ",".join("?" for _ in chunk)
            line_rows.extend(self.database.connection.execute(
                "SELECT id,invoice_id,base_quantity FROM sales_invoice_lines "
                "WHERE line_no>0 AND invoice_id IN ({})".format(placeholders), chunk,
            ).fetchall())
        line_ids = [str(row["id"]) for row in line_rows]
        for offset in range(0, len(line_ids), 400):
            chunk = line_ids[offset:offset + 400]
            placeholders = ",".join("?" for _ in chunk)
            returned_rows = self.database.connection.execute(
                "SELECT rl.sales_line_id,rl.returned_base_quantity FROM sales_return_lines rl "
                "JOIN sales_returns r ON r.id=rl.return_id WHERE r.status='تأییدشده' "
                "AND rl.sales_line_id IN ({})".format(placeholders), chunk,
            ).fetchall()
            for row in returned_rows:
                line_id = str(row["sales_line_id"])
                returned_by_line[line_id] = returned_by_line.get(line_id, Decimal("0")) + Decimal(
                    str(row["returned_base_quantity"] or "0")
                )
        grouped = {}
        for row in line_rows:
            invoice_id = str(row["invoice_id"])
            quantity = max(Decimal("0"), Decimal(str(row["base_quantity"] or "0")))
            grouped.setdefault(invoice_id, []).append((str(row["id"]), quantity))
        return {
            invoice_id for invoice_id, lines in grouped.items() if lines and all(
                quantity > 0 and returned_by_line.get(line_id, Decimal("0")) >= quantity
                for line_id, quantity in lines
            )
        }

    def get_deliverable_lines(self, invoice_id):
        invoice = self.get_invoice(invoice_id)
        if (not invoice or invoice.get("status") != "تأییدشده" or invoice.get("is_deleted")
                or invoice.get("inventory_sync_status") != "ثبت‌شده"):
            return []
        result = []
        for line in invoice.get("lines", ()):
            rows = self.database.connection.execute(
                """SELECT dl.delivered_base_quantity FROM sales_delivery_note_lines dl
                   JOIN sales_delivery_notes dn ON dn.id=dl.delivery_note_id
                   JOIN sales_invoices si ON si.id=dn.sales_invoice_id
                   WHERE dl.sales_line_id=? AND dn.status='قطعی'
                     AND si.status='تأییدشده' AND COALESCE(si.is_deleted,0)=0""",
                (str(line["id"]),),
            ).fetchall()
            prior = sum((Decimal(str(row[0] or "0")) for row in rows), Decimal("0"))
            returned_before, _net_before, _vat_before, returned_by_source = self._returned_line_totals(line["id"])
            original = Decimal(str(line.get("base_quantity") or "0"))
            remaining = max(Decimal("0"), original - prior - returned_before)
            source_balances = []
            for allocation in line.get("allocations") or ():
                source_id = str(allocation.get("source_id") or "")
                original_source_qty = Decimal(str(allocation.get("base_quantity") or "0"))
                delivered_source = self._delivered_source_quantity(line["id"], source_id)
                returned_source = returned_by_source.get(source_id, Decimal("0"))
                source_remaining = max(Decimal("0"), original_source_qty - delivered_source - returned_source)
                if source_remaining > 0:
                    source_balances.append({
                        "source_id": source_id,
                        "base_quantity": _decimal_text(source_remaining),
                        "cargo_mark_snapshot": allocation.get("cargo_mark_snapshot", ""),
                        "owner_name_snapshot": allocation.get("owner_name_snapshot", ""),
                        "source_document_no_snapshot": allocation.get("source_document_no_snapshot", ""),
                        "source_type_snapshot": allocation.get("source_type_snapshot", ""),
                    })
            item = dict(line)
            item["delivered_base_quantity_before"] = _decimal_text(prior)
            item["remaining_deliverable_base_quantity"] = _decimal_text(remaining)
            item["remaining_deliverable_sale_quantity"] = _decimal_text(
                Decimal(str(line.get("sale_quantity") or "0")) * remaining / original
            ) if original else "0"
            item["deliverable_by_source"] = source_balances
            result.append(item)
        return result

    def create_delivery_note(self, invoice_id, payload, actor_user_id):
        """Record partial/full physical delivery against a confirmed sale.

        Sales confirmation already issues the allocated stock. A delivery note is
        therefore an operational proof/hand-over record only and MUST NOT deduct
        inventory again.
        """
        invoice = self.get_invoice(invoice_id)
        if not invoice or invoice.get("status") != "تأییدشده" or invoice.get("is_deleted"):
            raise SalesValidationError("حواله تحویل فقط از فاکتور فروش قطعی و فعال صادر می‌شود.")
        if invoice.get("status") != "تأییدشده":
            raise SalesValidationError("حواله تحویل فقط از فاکتور فروش قطعی صادر می‌شود.")
        if invoice.get("inventory_sync_status") != "ثبت‌شده":
            raise SalesValidationError("تا زمان ثبت خروج موجودی فاکتور، حواله تحویل صادر نمی‌شود.")
        requested = list((payload or {}).get("lines") or ())
        if not requested:
            raise SalesValidationError("حداقل یک ردیف برای تحویل انتخاب کنید.")
        originals = {str(line["id"]): line for line in invoice.get("lines", ())}
        prepared = []
        used_by_line = {}
        requested_line_ids = set()
        for item in requested:
            line_id = str(item.get("sales_line_id") or "")
            original = originals.get(line_id)
            if not original:
                raise SalesValidationError("یکی از ردیف‌های حواله متعلق به فاکتور اصلی نیست.")
            if line_id in requested_line_ids:
                raise SalesValidationError("هر ردیف فاکتور در یک حواله فقط یک بار انتخاب شود؛ مقدارها را با هم جمع کنید.")
            requested_line_ids.add(line_id)
            qty = _decimal(item.get("delivered_base_quantity"), "مقدار تحویل به واحد پایه", positive=True)
            previous = self.database.connection.execute(
                """SELECT dl.delivered_base_quantity FROM sales_delivery_note_lines dl
                   JOIN sales_delivery_notes dn ON dn.id=dl.delivery_note_id
                   JOIN sales_invoices si ON si.id=dn.sales_invoice_id
                   WHERE dl.sales_line_id=? AND dn.status='قطعی'
                     AND si.status='تأییدشده' AND COALESCE(si.is_deleted,0)=0""", (line_id,)
            ).fetchall()
            delivered_before = sum((Decimal(str(row[0] or "0")) for row in previous), Decimal("0")) + used_by_line.get(line_id, Decimal("0"))
            returned_before, _return_net, _return_vat, returned_by_source = self._returned_line_totals(line_id)
            original_qty = Decimal(str(original.get("base_quantity") or "0"))
            if qty > original_qty - delivered_before - returned_before:
                raise SalesValidationError("مقدار تحویل از مانده تحویل‌نشده فاکتور بیشتر است.")
            original_allocs = list(original.get("allocations") or ())
            if not original_allocs:
                raise SalesValidationError("ردیابی منبع کالا در فاکتور اصلی پیدا نشد.")
            supplied = list(item.get("allocations") or ())
            allocs = []
            if supplied:
                for raw in supplied:
                    source_id = str(raw.get("source_id") or "")
                    src = next((a for a in original_allocs if str(a.get("source_id")) == source_id), None)
                    if not src:
                        raise SalesValidationError("منبع انتخاب‌شده برای حواله در فاکتور اصلی پیدا نشد.")
                    alloc_qty = _decimal(raw.get("base_quantity"), "مقدار تخصیص حواله", positive=True)
                    already = self._delivered_source_quantity(line_id, source_id) + returned_by_source.get(source_id, Decimal("0"))
                    original_source_qty = Decimal(str(src.get("base_quantity") or "0"))
                    current_for_src = sum((Decimal(str(a["base_quantity"])) for a in allocs if a["source_id"] == source_id), Decimal("0"))
                    if already + current_for_src + alloc_qty > original_source_qty:
                        raise SalesValidationError("مقدار تحویل از سهم این منبع در فاکتور اصلی بیشتر است.")
                    allocs.append({"source_id": source_id, "base_quantity": _decimal_text(alloc_qty),
                                   "cargo_mark_snapshot": src.get("cargo_mark_snapshot", ""),
                                   "owner_name_snapshot": src.get("owner_name_snapshot", ""),
                                   "source_document_no_snapshot": src.get("source_document_no_snapshot", "")})
            else:
                if len(original_allocs) != 1:
                    raise SalesValidationError("این ردیف از چند محموله/منبع تشکیل شده است؛ تخصیص مقدار تحویل به منبع دقیق الزامی است.")
                need = qty
                for src in original_allocs:
                    source_id = str(src.get("source_id") or "")
                    already = self._delivered_source_quantity(line_id, source_id) + returned_by_source.get(source_id, Decimal("0"))
                    original_source_qty = Decimal(str(src.get("base_quantity") or "0"))
                    current_for_src = sum((Decimal(str(a["base_quantity"])) for a in allocs if a["source_id"] == source_id), Decimal("0"))
                    take = min(need, max(Decimal("0"), original_source_qty - already - current_for_src))
                    if take > 0:
                        allocs.append({"source_id": source_id, "base_quantity": _decimal_text(take),
                                       "cargo_mark_snapshot": src.get("cargo_mark_snapshot", ""),
                                       "owner_name_snapshot": src.get("owner_name_snapshot", ""),
                                       "source_document_no_snapshot": src.get("source_document_no_snapshot", "")})
                        need -= take
                    if need <= 0:
                        break
                if need > 0:
                    raise SalesValidationError("مقدار تحویل بین منابع فاکتور قابل تخصیص نیست.")
            if sum((Decimal(a["base_quantity"]) for a in allocs), Decimal("0")) != qty:
                raise SalesValidationError("جمع تخصیص منابع حواله باید دقیقاً برابر مقدار تحویل باشد.")
            ratio = qty / original_qty
            prepared.append({
                "id": _id(), "sales_line_id": line_id, "product_id": original["product_id"],
                "product_name_snapshot": original["product_name_snapshot"],
                "delivered_base_quantity": _decimal_text(qty),
                "base_unit_name_snapshot": original["base_unit_name_snapshot"],
                "delivered_sale_quantity": _decimal_text(Decimal(str(original["sale_quantity"])) * ratio),
                "sale_unit_name_snapshot": original["sale_unit_name_snapshot"],
                "cargo_mark_snapshot": format_allocation_cargo_mark(allocs, original["base_unit_name_snapshot"]),
                "allocations": allocs,
            })
            used_by_line[line_id] = used_by_line.get(line_id, Decimal("0")) + qty

        now = _now()
        today = datetime.now().astimezone().date()
        jy, jm, jd = gregorian_to_jalali_parts(today)
        jalali_date = "{:04d}/{:02d}/{:02d}".format(jy, jm, jd)
        document_no = self.numbering_service.next_number("sales_delivery", on_date=today)
        note_id = _id()
        receiver = normalize_persian_display((payload or {}).get("receiver_name") or "").strip()
        notes = normalize_persian_display((payload or {}).get("notes") or "").strip()
        with self.database.transaction() as conn:
            conn.execute("""INSERT INTO sales_delivery_notes(
                id,document_no,jalali_date,gregorian_date,sales_invoice_id,sales_document_no_snapshot,
                customer_party_id,customer_name_snapshot,warehouse_id,warehouse_name_snapshot,
                receiver_name,notes,status,created_at,created_by_user_id
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,'قطعی',?,?)""",
                (note_id, document_no, jalali_date, today.isoformat(), invoice["id"], invoice["document_no"],
                 invoice["customer_party_id"], invoice["customer_name_snapshot"], invoice["warehouse_id"],
                 invoice["warehouse_name_snapshot"], receiver, notes, now, str(actor_user_id)))
            for line in prepared:
                conn.execute("""INSERT INTO sales_delivery_note_lines(
                    id,delivery_note_id,sales_line_id,product_id,product_name_snapshot,delivered_base_quantity,
                    base_unit_name_snapshot,delivered_sale_quantity,sale_unit_name_snapshot,cargo_mark_snapshot,allocations_json
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                    (line["id"], note_id, line["sales_line_id"], line["product_id"], line["product_name_snapshot"],
                     line["delivered_base_quantity"], line["base_unit_name_snapshot"], line["delivered_sale_quantity"],
                     line["sale_unit_name_snapshot"], line["cargo_mark_snapshot"],
                     json.dumps(line["allocations"], ensure_ascii=False)))
            self._audit(conn, "حواله تحویل", note_id, actor_user_id, "صدور حواله تحویل", {
                "document_no": document_no, "sales_document_no": invoice["document_no"],
                "receiver_name": receiver, "notes": notes,
                "delivered_line_count": len(prepared),
            }, now)
        return self.get_delivery_note(note_id)

    def _delivered_source_quantity(self, sales_line_id, source_id):
        rows = self.database.connection.execute(
            """SELECT dl.allocations_json FROM sales_delivery_note_lines dl
               JOIN sales_delivery_notes dn ON dn.id=dl.delivery_note_id
               JOIN sales_invoices si ON si.id=dn.sales_invoice_id
               WHERE dl.sales_line_id=? AND dn.status='قطعی'
                 AND si.status='تأییدشده' AND COALESCE(si.is_deleted,0)=0""",
            (str(sales_line_id),),
        ).fetchall()
        total = Decimal("0")
        for row in rows:
            for allocation in json.loads(row[0] or "[]"):
                if str(allocation.get("source_id")) == str(source_id):
                    total += Decimal(str(allocation.get("base_quantity") or "0"))
        return total

    def get_delivery_note(self, note_id):
        row = self.database.connection.execute("SELECT * FROM sales_delivery_notes WHERE id=?", (str(note_id),)).fetchone()
        if not row:
            return None
        item = dict(row)
        item["lines"] = []
        for line_row in self.database.connection.execute(
            "SELECT * FROM sales_delivery_note_lines WHERE delivery_note_id=? ORDER BY rowid", (str(note_id),)
        ).fetchall():
            line = dict(line_row)
            line["allocations"] = json.loads(line.pop("allocations_json", "[]") or "[]")
            item["lines"].append(line)
        return item

    def list_vat_documents(self):
        """Return posted sales invoices and sales returns in the VAT aggregator shape."""
        documents = []
        for invoice in self.database.connection.execute(
            "SELECT * FROM sales_invoices WHERE status='تأییدشده' ORDER BY gregorian_date,created_at"
        ).fetchall():
            item = dict(invoice)
            parts = str(item.get("jalali_date") or "").replace("-", "/").split("/")
            if len(parts) != 3:
                continue
            lines = self.database.connection.execute(
                "SELECT tax_category,net_tax_basis_minor AS net_amount_minor,vat_amount_minor FROM sales_invoice_lines WHERE invoice_id=? AND line_no>0 ORDER BY line_no",
                (item["id"],),
            ).fetchall()
            documents.append({"type": "sales_invoice", "status": "posted", "jalali_year": int(parts[0]),
                              "jalali_month": int(parts[1]), "document_no": item["document_no"],
                              "lines": [dict(line) for line in lines]})
        for returned in self.database.connection.execute(
            "SELECT * FROM sales_returns WHERE status='تأییدشده' ORDER BY gregorian_date,created_at"
        ).fetchall():
            item = dict(returned)
            parts = str(item.get("jalali_date") or "").replace("-", "/").split("/")
            if len(parts) != 3:
                continue
            lines = self.database.connection.execute(
                "SELECT tax_category,net_credit_minor AS net_amount_minor,vat_credit_minor AS vat_amount_minor FROM sales_return_lines WHERE return_id=? ORDER BY rowid",
                (item["id"],),
            ).fetchall()
            documents.append({"type": "sales_return", "status": "posted", "jalali_year": int(parts[0]),
                              "jalali_month": int(parts[1]), "document_no": item["document_no"],
                              "lines": [dict(line) for line in lines]})
        return documents

    def list_delivery_notes(self, search="", include_inactive=False):
        """List valid delivery receipts for live sales only.

        Immutable notes remain in the database for audit purposes, but canceled,
        soft-deleted, draft, or fully returned parent invoices cannot leave an
        operational receipt/queue row behind. ``include_inactive`` is reserved
        for explicit audit views.
        """
        if include_inactive:
            rows = [dict(row) for row in self.database.connection.execute(
                "SELECT * FROM sales_delivery_notes ORDER BY gregorian_date DESC,created_at DESC,document_no DESC"
            ).fetchall()]
        else:
            rows = [dict(row) for row in self.database.connection.execute(
                """SELECT dn.* FROM sales_delivery_notes dn
                   JOIN sales_invoices si ON si.id=dn.sales_invoice_id
                   WHERE dn.status='قطعی' AND si.status='تأییدشده'
                     AND COALESCE(si.is_deleted,0)=0
                     AND COALESCE(si.cancelled_at,'')=''
                     AND COALESCE(si.cancelled_by_user_id,'')=''
                     AND COALESCE(si.cancellation_reason,'')=''
                     AND COALESCE(si.deleted_at,'')=''
                     AND COALESCE(si.deleted_by_user_id,'')=''
                   ORDER BY dn.gregorian_date DESC,dn.created_at DESC,dn.document_no DESC"""
            ).fetchall()]
            inactive_ids = self._fully_returned_sales_invoice_ids(
                [row.get("sales_invoice_id") for row in rows]
            )
            if inactive_ids:
                rows = [row for row in rows if str(row.get("sales_invoice_id") or "") not in inactive_ids]
        if str(search or "").strip():
            rows = [row for row in rows if search_matches(
                search, row.get("document_no"), row.get("sales_document_no_snapshot"),
                row.get("customer_name_snapshot"), row.get("receiver_name"),
                row.get("notes"), row.get("jalali_date"),
            )]
        return rows

    def get_pending_confirmed_revision(self, invoice_id):
        """Return the last uncompleted confirmed-invoice revision for a draft.

        The stock reversal and the immutable "prior snapshot" audit event are
        committed before the draft rewrite.  A process interruption after that
        point must be resumable without reversing inventory or commissions twice.
        """
        invoice = self.database.connection.execute(
            "SELECT status FROM sales_invoices WHERE id=?",
            (str(invoice_id),),
        ).fetchone()
        if not invoice or invoice["status"] != "پیش‌نویس":
            return None
        row = self.database.connection.execute(
            "SELECT event_type,details_json,occurred_at FROM sales_audit "
            "WHERE document_type=? AND document_id=? "
            "AND event_type='ویرایش نسخه قطعی - سابقه پیش از اصلاح' "
            "ORDER BY rowid DESC LIMIT 1",
            ("فاکتور فروش", str(invoice_id)),
        ).fetchone()
        if not row:
            return None
        try:
            details = json.loads(row["details_json"] or "{}")
        except Exception:
            return None
        revision_id = str(details.get("revision_id") or "").strip()
        if not revision_id:
            return None
        return {"revision_id": revision_id,
                "reason": str(details.get("reason") or ""),
                "snapshot": details,
                "occurred_at": row["occurred_at"]}

    def get_invoice(self, invoice_id):
        row = self.database.connection.execute("SELECT * FROM sales_invoices WHERE id=?", (str(invoice_id),)).fetchone()
        if not row:
            return None
        item = dict(row)
        # The saved field is a requested allocation. Only report it as a
        # settlement when an active immutable accounting application exists.
        item["customer_club_credit_applied_minor"] = 0
        try:
            accounting = getattr(self, "accounting_service", None)
            if accounting is not None and int(item.get("customer_club_credit_minor") or 0) > 0:
                application = accounting.get_customer_club_credit_application(str(invoice_id), active_only=True)
                if application and (
                    str(application.get("party_id") or "") == str(item.get("customer_party_id") or "")
                    and str(application.get("currency_code") or "").upper() == str(item.get("base_currency") or "").upper()
                    and int(application.get("amount_minor") or 0) == int(item.get("customer_club_credit_minor") or 0)
                ):
                    item["customer_club_credit_applied_minor"] = int(application.get("amount_minor") or 0)
        except Exception:
            # Printing must never infer a settlement when accounting status is
            # unavailable or inconsistent. The requested amount remains stored.
            item["customer_club_credit_applied_minor"] = 0
        lines = self.database.connection.execute("SELECT * FROM sales_invoice_lines WHERE invoice_id=? AND line_no>0 ORDER BY line_no", (str(invoice_id),)).fetchall()
        item["lines"] = []
        for line_row in lines:
            line = dict(line_row)
            line["allocations"] = json.loads(line.pop("allocations_json", "[]") or "[]")
            # Historical invoices may have been saved before the line-level cargo
            # mark snapshot was populated. Source records live in the independent
            # inventory.sqlite3 database (NOT sales.sqlite3); purchase and
            # consignment line snapshots live in their own document databases.
            # Read those stores only to enrich this in-memory response. Never
            # rewrite immutable historical invoice or stock records here.
            inventory_db = getattr(getattr(self, "inventory_service", None), "database", None)
            inventory_conn = getattr(inventory_db, "connection", None)
            for allocation in line["allocations"]:
                if not isinstance(allocation, dict):
                    continue
                current_mark = str(allocation.get("cargo_mark_snapshot") or "").strip()
                if current_mark and not _is_generic_inventory_cargo_mark(current_mark):
                    continue
                source_id = str(allocation.get("source_id") or "").strip()
                source_row = None
                if source_id and inventory_conn is not None:
                    try:
                        source_row = inventory_conn.execute(
                            "SELECT source_type,cargo_mark,source_line_id FROM inventory_sources WHERE id=?",
                            (source_id,),
                        ).fetchone()
                    except Exception:
                        source_row = None
                source_data = dict(source_row) if source_row else {}
                source_type = str(source_data.get("source_type") or allocation.get("source_type_snapshot") or "")
                source_line_id = (source_data.get("source_line_id") or
                                  allocation.get("source_line_id_snapshot") or "")
                source_mark = self._resolve_source_cargo_mark(
                    source_data, source_type, source_line_id,
                )
                allocation["cargo_mark_snapshot"] = (
                    source_mark if not _is_generic_inventory_cargo_mark(source_mark) else ""
                )
                if source_type and not allocation.get("source_type_snapshot"):
                    allocation["source_type_snapshot"] = source_type
                if source_line_id and not allocation.get("source_line_id_snapshot"):
                    allocation["source_line_id_snapshot"] = source_line_id
            if line["allocations"]:
                base_unit_name = str(line.get("base_unit_name_snapshot") or "")
                line["cargo_mark"] = format_allocation_cargo_mark(line["allocations"], base_unit_name)
                line["cargo_mark_snapshot"] = line["cargo_mark"]
            else:
                line["cargo_mark"] = str(line.get("cargo_mark_snapshot") or "")
            base_unit = self.catalog_service.get_unit(line.get("base_unit_id")) if line.get("base_unit_id") else None
            line["base_unit_dimension_snapshot"] = (base_unit or {}).get("dimension", "")
            # Older versions calculated these values on-screen but did not write
            # the columns. Reconstruct what is still derivable from immutable line
            # snapshots without modifying historical rows in place.
            raw_weight = line.get("sale_weight_value_snapshot")
            weight_unit = self.catalog_service.get_unit(line.get("sale_weight_unit_id")) if line.get("sale_weight_unit_id") else None
            weight_factor = _weight_unit_factor_to_kg(weight_unit) if raw_weight not in (None, "") else None
            try:
                net_kg = (Decimal(str(raw_weight)) * weight_factor
                          if raw_weight not in (None, "") and weight_factor is not None else None)
                tare_grams = Decimal(str(line.get("tare_per_package_grams_snapshot") or "0"))
                count_text = str(line.get("container_count_snapshot") or "").strip()
                if count_text:
                    container_count = Decimal(count_text)
                else:
                    quantity = Decimal(str(line.get("sale_quantity") or "0"))
                    sale_unit = self.catalog_service.get_unit(line.get("sale_unit_id")) if line.get("sale_unit_id") else None
                    sold_by_weight = bool(sale_unit and sale_unit.get("dimension") == "وزن")
                    if not sold_by_weight and line.get("sale_weight_unit_name_snapshot"):
                        sold_by_weight = str(line.get("sale_unit_name_snapshot") or "").replace(" ", "") == str(line.get("sale_weight_unit_name_snapshot") or "").replace(" ", "")
                    inferred = quantity if (line.get("package_id_snapshot") or not sold_by_weight) else Decimal("1")
                    container_count = inferred if inferred == inferred.to_integral_value() and inferred > 0 else Decimal("1")
                    line["container_count_snapshot"] = _decimal_text(container_count)
                tare_kg = (container_count * tare_grams / Decimal("1000")
                           if raw_weight not in (None, "") else None)
                if not line.get("net_weight_kg_snapshot") and net_kg is not None:
                    line["net_weight_kg_snapshot"] = _decimal_text(net_kg)
                if not line.get("tare_weight_kg_snapshot") and tare_kg is not None:
                    line["tare_weight_kg_snapshot"] = _decimal_text(tare_kg)
                if not line.get("gross_weight_kg_snapshot") and net_kg is not None and tare_kg is not None:
                    line["gross_weight_kg_snapshot"] = _decimal_text(net_kg + tare_kg)
            except (InvalidOperation, TypeError, ValueError):
                pass
            item["lines"].append(line)
        item["transport_costs"] = [dict(row) for row in self.database.connection.execute(
            "SELECT * FROM sales_transport_costs WHERE invoice_id=? ORDER BY CASE leg_code WHEN 'to_depot' THEN 0 ELSE 1 END",
            (str(invoice_id),)).fetchall()]
        return item

    def _validate_invoice_allocations(self, invoice_id, lines, warehouse_id):
        # Validate each row's shape/snapshots first, then aggregate by source over
        # the entire invoice. Checking rows independently lets two rows each claim
        # 8 kg from a 10 kg source and incorrectly confirm a 16 kg invoice.
        normalized = []
        aggregate_by_source = {}
        for line in lines:
            data = dict(line)
            old_allocations = json.loads(data.get("allocations_json") or "[]")
            data["allocations"] = old_allocations
            allocations = self._validated_allocations(data, warehouse_id, require=True)
            for allocation in allocations:
                source_id = str(allocation["source_id"])
                aggregate_by_source[source_id] = (
                    aggregate_by_source.get(source_id, Decimal("0"))
                    + Decimal(str(allocation["base_quantity"]))
                )
            normalized.append((str(line["id"]), old_allocations, allocations))

        for source_id, requested_quantity in aggregate_by_source.items():
            balance = self.inventory_service.get_source_balance(source_id, warehouse_id, "قابل برداشت")
            if requested_quantity > balance:
                raise SalesValidationError(
                    "جمع تخصیص‌های این فاکتور از منبع موجودی {} بیشتر است؛ مقدار درخواستی {} و موجودی قابل برداشت {} است."
                    .format(source_id, requested_quantity, balance)
                )

        updates = [(line_id, json.dumps(allocations, ensure_ascii=False))
                   for line_id, old, allocations in normalized if allocations != old]
        if updates:
            # Write all refreshed snapshots together only after every source
            # allocation passed the invoice-wide aggregate validation.
            with self.database.transaction() as conn:
                for line_id, allocation_json in updates:
                    conn.execute("UPDATE sales_invoice_lines SET allocations_json=? WHERE id=?",
                                 (allocation_json, line_id))

    @staticmethod
    def _round_minor(value):
        return int(Decimal(value).quantize(Decimal("1"), rounding=ROUND_HALF_UP))

    def _create_commission_entries(self, conn, invoice, line, allocations, actor_user_id,
                                   allow_negative_margin=False, allocated_net_override=None):
        """Create immutable owner/commission accruals, one row per consignment source."""
        base_qty = Decimal(str(line["base_quantity"] or "0"))
        if base_qty <= 0:
            raise SalesValidationError("مقدار پایه ردیف فروش برای محاسبه حق‌العمل معتبر نیست.")
        total_net = int(line["net_tax_basis_minor"] or 0)  # after discounts; before VAT and freight
        net_remaining = total_net
        qty_remaining = sum((Decimal(str(a["base_quantity"])) for a in allocations), Decimal("0"))
        if qty_remaining != base_qty:
            raise SalesValidationError("جمع تخصیص منبع با مقدار فروش برای محاسبه سهم صاحب بار برابر نیست.")
        override_raw = str(line["owner_commission_rate_percent"] if "owner_commission_rate_percent" in line.keys() else "").strip()
        consignment_allocations = [a for a in allocations if a.get("source_type_snapshot") == "امانی"]
        if override_raw and not consignment_allocations:
            raise SalesValidationError("این کالا از موجودی خریداری‌شدهٔ فروشگاه است و حق‌العمل صاحب جنس ندارد؛ درصد حق‌العمل را خالی بگذارید.")
        if override_raw and any(str(a.get("commission_mode") or "بدون قرارداد") != "درصد از فروش خالص"
                                for a in consignment_allocations):
            raise SalesValidationError("تغییر درصد این کالا فقط وقتی مجاز است که قرارداد تمام محموله‌های امانی آن «درصد از فروش خالص» باشد.")
        for index, allocation in enumerate(allocations):
            qty = Decimal(str(allocation["base_quantity"]))
            if index == len(allocations) - 1:
                allocated_net = net_remaining
            else:
                allocated_net = self._round_minor(Decimal(total_net) * qty / base_qty)
                net_remaining -= allocated_net
            if allocation.get("source_type_snapshot") != "امانی":
                continue  # purchased store stock has no consignment owner commission
            contract_mode = str(allocation.get("commission_mode") or "بدون قرارداد")
            contract_value = Decimal(str(allocation.get("commission_value") or "0"))
            if override_raw:
                mode = "درصد از فروش خالص"
                value = self._broker_rate(override_raw, "درصد حق‌العمل این کالا")
                override_snapshot = format(value, "f")
            else:
                mode, value, override_snapshot = contract_mode, contract_value, ""
            if mode not in ("درصد از فروش خالص", "مبلغ ثابت به‌ازای واحد", "قیمت توافقی صاحب بار"):
                raise SalesValidationError("قرارداد حق‌العمل برای یکی از منابع فروش معتبر نیست.")
            factor = Decimal(str(allocation.get("commission_factor_to_base") or "1"))
            if factor <= 0:
                raise SalesValidationError("ضریب تبدیل واحد قرارداد حق‌العمل معتبر نیست.")
            contract_qty = qty / factor
            commission_qty_text = format(contract_qty.normalize(), "f")
            commission_unit = allocation.get("commission_unit_name_snapshot") or line["base_unit_name_snapshot"]
            if mode == "درصد از فروش خالص":
                if value < 0 or value > 100 or (value == 0 and not override_snapshot):
                    raise SalesValidationError("درصد حق‌العمل باید بیشتر از صفر و حداکثر ۱۰۰ باشد؛ صفر فقط برای معافیت همین ردیف مجاز است.")
                commission_minor = self._round_minor(Decimal(allocated_net) * value / Decimal("100"))
                owner_payable = allocated_net - commission_minor
                shop_margin = 0
            elif mode == "مبلغ ثابت به‌ازای واحد":
                if value <= 0:
                    raise SalesValidationError("مبلغ ثابت حق‌العمل باید بیشتر از صفر باشد.")
                commission_minor = self._round_minor(value * contract_qty)
                if commission_minor > allocated_net and not allow_negative_margin:
                    raise SalesValidationError(
                        "مبلغ ثابت حق‌العمل از فروش خالص این سهم بیشتر است؛ قطعی‌سازی متوقف شد. "
                        "برای ثبت زیان، تأیید مدیر مجاز لازم است."
                    )
                owner_payable = max(0, allocated_net - commission_minor)
                shop_margin = allocated_net - owner_payable - commission_minor
            else:
                if value <= 0:
                    raise SalesValidationError("قیمت توافقی صاحب بار باید بیشتر از صفر باشد.")
                owner_payable = self._round_minor(value * contract_qty)
                shop_margin = allocated_net - owner_payable
                commission_minor = shop_margin
                if shop_margin < 0 and not allow_negative_margin:
                    raise SalesValidationError(
                        "قیمت خالص فروش از قیمت توافقی صاحب بار کمتر است. برای حفظ حق صاحب بار، قطعی‌سازی متوقف شد؛ "
                        "اگه مدیر مجاز زیان رو تأیید کرده، سند رو با مجوز مخصوص قطعی کن."
                    )
            conn.execute("""INSERT INTO sales_commission_entries(
                id,invoice_id,invoice_no_snapshot,invoice_line_id,source_id,source_type_snapshot,
                source_document_no_snapshot,consignment_id_snapshot,owner_party_id,owner_name_snapshot,
                customer_party_id,customer_name_snapshot,product_id,product_name_snapshot,cargo_mark_snapshot,
                sold_base_quantity,base_unit_name_snapshot,commission_quantity,commission_unit_name_snapshot,
                allocated_net_sale_minor,unit_price_minor,price_basis_mode,pricing_unit_name_snapshot,net_sale_per_base_unit,
                commission_mode,commission_value,commission_amount_minor,owner_payable_minor,shop_margin_minor,
                currency,created_at,actor_user_id,contract_commission_mode_snapshot,
                contract_commission_value_snapshot,invoice_override_rate_percent
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (_id(), invoice["id"], invoice["document_no"], line["id"], allocation["source_id"],
                 allocation.get("source_type_snapshot", "امانی"), allocation.get("source_document_no_snapshot", ""),
                 allocation.get("consignment_id_snapshot", ""), allocation.get("owner_party_id_snapshot", ""),
                 allocation.get("owner_name_snapshot", ""), invoice["customer_party_id"],
                 invoice["customer_name_snapshot"], line["product_id"], line["product_name_snapshot"],
                 allocation.get("cargo_mark_snapshot", ""), format(qty.normalize(), "f"),
                 line["base_unit_name_snapshot"], commission_qty_text, commission_unit, allocated_net,
                 int(line["unit_price_minor"]), line["price_basis_mode"],
                 line["sale_weight_unit_name_snapshot"] if line["price_basis_mode"] == "وزن" else line["sale_unit_name_snapshot"],
                 format((Decimal(allocated_net) / qty).normalize(), "f"),
                 mode, format(value.normalize(), "f"), commission_minor, owner_payable, shop_margin,
                 invoice["base_currency"], _now(), str(actor_user_id), contract_mode,
                 format(contract_value.normalize(), "f"), override_snapshot))

    def list_store_owned_sales_report_rows(self):
        """Read confirmed sales allocated to purchased/store stock for the internal ledger only.

        These rows are deliberately not inserted into ``sales_commission_entries`` and
        are never returned by ``list_owner_commission_entries``: purchased stock does
        not create a cargo-owner commission payable. This read-only report projection
        lets the shop's internal ledger show such sales and the invoice's recorded
        intermediary rate without changing accounting or immutable commission history.
        """
        conn = self.database.connection
        rows = conn.execute(
            """SELECT i.id AS invoice_id,i.document_no AS invoice_no_snapshot,
                      i.jalali_date AS invoice_jalali_date,i.gregorian_date AS invoice_gregorian_date,
                      i.created_at,i.base_currency AS currency,i.customer_name_snapshot,
                      i.warehouse_name_snapshot AS invoice_warehouse_name_snapshot,
                      i.broker_party_id AS invoice_broker_party_id,
                      i.broker_name_snapshot AS invoice_broker_name_snapshot,
                      i.broker_rate_percent AS invoice_broker_rate_percent,
                      i.broker_commission_minor AS invoice_broker_commission_minor,
                      i.broker_commission_detail_version AS broker_commission_detail_version,
                      be.party_id AS invoice_broker_line_party_id,
                      be.party_name_snapshot AS invoice_broker_line_name_snapshot,
                      COALESCE(NULLIF(l.broker_rate_percent,''),i.broker_rate_percent) AS invoice_broker_line_rate_percent,
                      l.net_tax_basis_minor AS invoice_broker_line_basis_minor,
                      MAX(0,COALESCE(be.commission_amount_minor,0)-COALESCE((SELECT SUM(a.reversal_minor)
                          FROM sales_broker_commission_adjustments a WHERE a.entry_id=be.id),0))
                          AS invoice_broker_line_commission_minor,
                      l.id AS invoice_line_id,l.line_no AS invoice_line_no_snapshot,
                      l.product_name_snapshot,l.product_code_snapshot,l.base_unit_name_snapshot,
                      l.base_quantity AS invoice_line_base_quantity,l.gross_minor AS invoice_line_gross_minor,
                      l.net_tax_basis_minor AS invoice_line_net_minor,l.cargo_mark,
                      l.allocations_json
               FROM sales_invoices i JOIN sales_invoice_lines l ON l.invoice_id=i.id
               LEFT JOIN sales_broker_commission_entries be ON be.invoice_id=i.id AND be.invoice_line_id=l.id
               WHERE i.status='تأییدشده' AND COALESCE(i.is_deleted,0)=0
                 AND COALESCE(i.cancelled_at,'')='' AND COALESCE(i.cancelled_by_user_id,'')=''
                 AND COALESCE(i.cancellation_reason,'')='' AND COALESCE(i.deleted_at,'')=''
                 AND COALESCE(i.deleted_by_user_id,'')=''
               ORDER BY i.gregorian_date DESC,i.created_at DESC,i.document_no DESC,l.line_no"""
        ).fetchall()
        if not rows:
            return []

        existing_commission_sources = set()
        try:
            existing_commission_sources = {
                (str(item["invoice_id"] or ""), str(item["invoice_line_id"] or ""), str(item["source_id"] or ""))
                for item in conn.execute(
                    "SELECT invoice_id,invoice_line_id,source_id FROM sales_commission_entries"
                ).fetchall()
            }
        except sqlite3.Error:
            existing_commission_sources = set()

        adjustments = {}
        try:
            for item in conn.execute(
                    """SELECT sales_line_id,source_id,
                              COALESCE(SUM(returned_base_quantity),0) AS returned_base_quantity,
                              COALESCE(SUM(net_credit_minor),0) AS returned_net_minor
                       FROM sales_return_commission_adjustments
                       GROUP BY sales_line_id,source_id""").fetchall():
                adjustments[(str(item["sales_line_id"] or ""), str(item["source_id"] or ""))] = {
                    "returned_base_quantity": Decimal(str(item["returned_base_quantity"] or "0")),
                    "returned_net_minor": int(item["returned_net_minor"] or 0),
                }
        except sqlite3.Error:
            # Older profiles may predate source-level return adjustments.
            adjustments = {}

        def split_amount(total, quantity, total_quantity):
            if total_quantity <= 0 or quantity <= 0 or total <= 0:
                return 0
            if quantity >= total_quantity:
                return int(total)
            return int((Decimal(int(total)) * quantity / total_quantity).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP))

        result = []
        for raw in rows:
            row = dict(raw)
            try:
                allocations = json.loads(row.get("allocations_json") or "[]")
            except (TypeError, ValueError):
                continue
            if not isinstance(allocations, list) or not allocations:
                continue
            normalized = []
            total_quantity = Decimal("0")
            for allocation in allocations:
                if not isinstance(allocation, dict):
                    continue
                try:
                    quantity = Decimal(str(allocation.get("base_quantity") or "0"))
                except (InvalidOperation, TypeError, ValueError):
                    quantity = Decimal("0")
                if not quantity.is_finite() or quantity <= 0:
                    continue
                normalized.append((allocation, quantity))
                total_quantity += quantity
            if not normalized or total_quantity <= 0:
                continue

            gross_total = int(row.get("invoice_line_gross_minor") or row.get("invoice_line_net_minor") or 0)
            net_total = int(row.get("invoice_line_net_minor") or 0)
            gross_assigned = 0
            net_assigned = 0
            for index, (allocation, quantity) in enumerate(normalized):
                if index == len(normalized) - 1:
                    gross_share = max(0, gross_total - gross_assigned)
                    net_share = max(0, net_total - net_assigned)
                else:
                    gross_share = split_amount(gross_total, quantity, total_quantity)
                    net_share = split_amount(net_total, quantity, total_quantity)
                    gross_assigned += gross_share
                    net_assigned += net_share

                source_type = str(allocation.get("source_type_snapshot") or "").strip()
                if source_type not in ("خرید", "موجودی فروشگاه", "موجودی متعلق به فروشگاه"):
                    continue
                source_id = str(allocation.get("source_id") or "")
                if (str(row.get("invoice_id") or ""), str(row.get("invoice_line_id") or ""), source_id) in existing_commission_sources:
                    continue
                adjustment = adjustments.get((str(row.get("invoice_line_id") or ""), source_id), {})
                returned_quantity = max(Decimal("0"), Decimal(str(adjustment.get("returned_base_quantity") or "0")))
                net_quantity = max(Decimal("0"), quantity - returned_quantity)
                net_amount = max(0, net_share - int(adjustment.get("returned_net_minor") or 0))
                if net_quantity <= 0 or net_amount <= 0:
                    continue
                source_document_no = str(allocation.get("source_document_no_snapshot") or "")
                result.append({
                    "id": "store-stock:{}:{}:{}".format(row.get("invoice_id", ""), row.get("invoice_line_id", ""), source_id),
                    "invoice_id": row.get("invoice_id", ""),
                    "invoice_line_id": row.get("invoice_line_id", ""),
                    "invoice_line_no_snapshot": row.get("invoice_line_no_snapshot", 0),
                    "invoice_no_snapshot": row.get("invoice_no_snapshot", ""),
                    "invoice_jalali_date": row.get("invoice_jalali_date", ""),
                    "invoice_gregorian_date": row.get("invoice_gregorian_date", ""),
                    "created_at": row.get("created_at", ""),
                    "invoice_broker_party_id": row.get("invoice_broker_party_id", ""),
                    "invoice_broker_name_snapshot": row.get("invoice_broker_name_snapshot", ""),
                    "invoice_broker_rate_percent": row.get("invoice_broker_rate_percent", ""),
                    "invoice_broker_commission_minor": int(row.get("invoice_broker_commission_minor") or 0),
                    "broker_commission_detail_version": int(row.get("broker_commission_detail_version") or 0),
                    "invoice_broker_line_party_id": row.get("invoice_broker_line_party_id", ""),
                    "invoice_broker_line_name_snapshot": row.get("invoice_broker_line_name_snapshot", ""),
                    "invoice_broker_line_rate_percent": row.get("invoice_broker_line_rate_percent", ""),
                    "invoice_broker_line_basis_minor": int(row.get("invoice_broker_line_basis_minor") or 0),
                    "invoice_broker_line_commission_minor": int(row.get("invoice_broker_line_commission_minor") or 0),
                    "broker_party_id": row.get("invoice_broker_line_party_id") or row.get("invoice_broker_party_id", ""),
                    "broker_name_snapshot": row.get("invoice_broker_line_name_snapshot") or row.get("invoice_broker_name_snapshot", ""),
                    "broker_rate_percent": row.get("invoice_broker_line_rate_percent") or row.get("invoice_broker_rate_percent", ""),
                    "source_document_no_snapshot": source_document_no,
                    "consignment_no_snapshot": "",
                    "source_type_snapshot": source_type,
                    "source_id": source_id,
                    "owner_party_id": "",
                    "owner_name_snapshot": "موجودی فروشگاه",
                    "customer_name_snapshot": row.get("customer_name_snapshot", ""),
                    "product_name_snapshot": row.get("product_name_snapshot", ""),
                    "product_code_snapshot": row.get("product_code_snapshot", ""),
                    "cargo_mark_snapshot": "",
                    "invoice_warehouse_name_snapshot": row.get("invoice_warehouse_name_snapshot", ""),
                    "net_sold_base_quantity": str(net_quantity),
                    "sold_base_quantity": str(net_quantity),
                    "base_unit_name_snapshot": row.get("base_unit_name_snapshot", ""),
                    "net_allocated_net_sale_minor": net_amount,
                    "allocated_net_sale_minor": net_amount,
                    "allocated_gross_minor": gross_share,
                    "discount_and_returns_minor": max(0, gross_share - net_amount),
                    "net_commission_amount_minor": 0,
                    "commission_amount_minor": 0,
                    "net_owner_payable_minor": 0,
                    "owner_payable_minor": 0,
                    "net_shop_margin_minor": 0,
                    "shop_margin_minor": 0,
                    "currency": row.get("currency", "IRT"),
                    "store_owned_stock": True,
                })
        return result

    def list_owner_commission_entries(self, owner_party_id="", search=""):
        clauses, params = [], []
        if owner_party_id:
            clauses.append("owner_party_id=?")
            params.append(str(owner_party_id))
        sql = "SELECT e.*,i.jalali_date AS invoice_jalali_date,i.gregorian_date AS invoice_gregorian_date, " \
              "i.warehouse_id AS invoice_warehouse_id,i.warehouse_name_snapshot AS invoice_warehouse_name_snapshot, " \
              "i.broker_party_id AS invoice_broker_party_id, " \
              "i.broker_name_snapshot AS invoice_broker_name_snapshot, " \
              "i.broker_rate_percent AS invoice_broker_rate_percent, " \
              "i.broker_commission_minor AS invoice_broker_commission_minor, " \
              "i.broker_commission_detail_version AS broker_commission_detail_version, " \
              "be.party_id AS invoice_broker_line_party_id,be.party_name_snapshot AS invoice_broker_line_name_snapshot, " \
              "COALESCE(NULLIF(l.broker_rate_percent,''),i.broker_rate_percent) AS invoice_broker_line_rate_percent, " \
              "l.net_tax_basis_minor AS invoice_broker_line_basis_minor, " \
              "MAX(0,COALESCE(be.commission_amount_minor,0)-COALESCE((SELECT SUM(a.reversal_minor) FROM sales_broker_commission_adjustments a WHERE a.entry_id=be.id),0)) AS invoice_broker_line_commission_minor, " \
              "l.line_no AS invoice_line_no_snapshot,l.gross_minor AS invoice_line_gross_minor, " \
              "l.base_quantity AS invoice_line_base_quantity " \
              "FROM sales_commission_entries e JOIN sales_invoices i ON i.id=e.invoice_id " \
              "JOIN sales_invoice_lines l ON l.id=e.invoice_line_id " \
              "LEFT JOIN sales_broker_commission_entries be ON be.invoice_id=i.id AND be.invoice_line_id=l.id"
        if clauses:
            clauses = [clause.replace("owner_party_id", "e.owner_party_id") for clause in clauses]
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY i.gregorian_date DESC,e.created_at DESC,i.document_no DESC,e.id DESC"
        rows = [dict(row) for row in self.database.connection.execute(sql, params).fetchall()]
        # A consignment number is stored in the inventory-source snapshot, while
        # the immutable commission row stores the source document number. Read
        # the explicit consignment number from the source database when possible.
        try:
            inventory_conn = self.inventory_service.database.connection
            source_ids = sorted({str(row.get("source_id") or "") for row in rows if row.get("source_id")})
            source_details = {}
            for offset in range(0, len(source_ids), 400):
                chunk = source_ids[offset:offset + 400]
                if not chunk:
                    continue
                placeholders = ",".join("?" for _ in chunk)
                for source_row in inventory_conn.execute(
                        "SELECT id,consignment_no,source_document_no FROM inventory_sources WHERE id IN ({})".format(placeholders),
                        chunk).fetchall():
                    source_details[str(source_row["id"])] = dict(source_row)
            for row in rows:
                source_detail = source_details.get(str(row.get("source_id") or ""), {})
                row["consignment_no_snapshot"] = str(source_detail.get("consignment_no") or "")
                row["source_document_no_snapshot"] = str(
                    row.get("source_document_no_snapshot") or source_detail.get("source_document_no") or "")
        except Exception:
            # Older deployments may not expose source metadata here; the saved
            # document-number snapshot remains a safe fallback for reporting.
            for row in rows:
                row.setdefault("consignment_no_snapshot", "")
        # Aggregate all returned-line adjustments in one indexed query instead
        # of issuing five columns' worth of work through one SELECT per entry.
        # Decimal quantity aggregation remains in Python to avoid SQLite REAL
        # rounding for fractional stock units.
        adjustment_sql = """SELECT a.sales_line_id,a.source_id,a.returned_base_quantity,
                                   a.net_credit_minor,a.commission_reversal_minor,
                                   a.owner_payable_reversal_minor,a.shop_margin_reversal_minor
                            FROM sales_return_commission_adjustments a
                            JOIN sales_commission_entries e
                              ON e.invoice_line_id=a.sales_line_id AND e.source_id=a.source_id"""
        adjustment_params = []
        if owner_party_id:
            adjustment_sql += " WHERE e.owner_party_id=?"
            adjustment_params.append(str(owner_party_id))
        adjustment_rows = self.database.connection.execute(
            adjustment_sql, adjustment_params,
        ).fetchall()
        adjustments_by_entry = {}
        for item in adjustment_rows:
            key = (str(item["sales_line_id"]), str(item["source_id"]))
            totals = adjustments_by_entry.setdefault(key, {
                "returned_base_quantity": Decimal("0"),
                "returned_net_credit_minor": 0,
                "commission_reversal_minor": 0,
                "owner_payable_reversal_minor": 0,
                "shop_margin_reversal_minor": 0,
            })
            totals["returned_base_quantity"] += Decimal(str(item["returned_base_quantity"] or "0"))
            totals["returned_net_credit_minor"] += int(item["net_credit_minor"] or 0)
            totals["commission_reversal_minor"] += int(item["commission_reversal_minor"] or 0)
            totals["owner_payable_reversal_minor"] += int(item["owner_payable_reversal_minor"] or 0)
            totals["shop_margin_reversal_minor"] += int(item["shop_margin_reversal_minor"] or 0)

        # Owner-safe return disposition trace, indexed by source and invoice line.
        # Only the source tied to the commission entry is included in that owner's
        # row; other allocations on the same returned sale line are not exposed.
        disposition_allocations_by_entry = {}
        try:
            disposition_sql = """SELECT a.sales_line_id,a.source_id,rl.allocations_json,rl.stock_state
                                FROM sales_return_commission_adjustments a
                                JOIN sales_return_lines rl ON rl.id=a.return_line_id
                                JOIN sales_commission_entries e
                                  ON e.invoice_line_id=a.sales_line_id AND e.source_id=a.source_id"""
            disposition_params = []
            if owner_party_id:
                disposition_sql += " WHERE e.owner_party_id=?"
                disposition_params.append(str(owner_party_id))
            disposition_rows = self.database.connection.execute(
                disposition_sql, disposition_params,
            ).fetchall()
            for disposition_row in disposition_rows:
                key = (str(disposition_row["sales_line_id"]), str(disposition_row["source_id"]))
                try:
                    raw_allocations = json.loads(disposition_row["allocations_json"] or "[]")
                except (TypeError, ValueError):
                    raw_allocations = []
                for raw_allocation in raw_allocations:
                    if str(raw_allocation.get("source_id") or "") != key[1]:
                        continue
                    allocation = dict(raw_allocation)
                    allocation.setdefault("stock_state", disposition_row["stock_state"] or "قرنطینه")
                    disposition_allocations_by_entry.setdefault(key, []).append(allocation)
        except (sqlite3.Error, KeyError, TypeError, ValueError):
            disposition_allocations_by_entry = {}

        revision_sql = """SELECT invoice_line_id,source_id,reversed_sold_base_quantity,
                                  allocated_net_sale_delta_minor,commission_delta_minor,
                                  owner_payable_delta_minor,shop_margin_delta_minor
                           FROM sales_commission_revision_adjustments"""
        revision_params = []
        if owner_party_id:
            revision_sql += " WHERE owner_party_id=?"
            revision_params.append(str(owner_party_id))
        revision_rows = self.database.connection.execute(revision_sql, revision_params).fetchall()
        revision_by_entry = {}
        for item in revision_rows:
            key = (str(item["invoice_line_id"]), str(item["source_id"]))
            totals = revision_by_entry.setdefault(key, {
                "sold_qty_delta": Decimal("0"), "allocated_net_delta": 0,
                "commission_delta": 0, "owner_payable_delta": 0, "shop_margin_delta": 0,
            })
            totals["sold_qty_delta"] += Decimal(str(item["reversed_sold_base_quantity"] or "0"))
            totals["allocated_net_delta"] += int(item["allocated_net_sale_delta_minor"] or 0)
            totals["commission_delta"] += int(item["commission_delta_minor"] or 0)
            totals["owner_payable_delta"] += int(item["owner_payable_delta_minor"] or 0)
            totals["shop_margin_delta"] += int(item["shop_margin_delta_minor"] or 0)

        for row in rows:
            key = (str(row["invoice_line_id"]), str(row["source_id"]))
            totals = adjustments_by_entry.get(key, {})
            revision = revision_by_entry.get(key, {})
            row["returned_base_quantity"] = _decimal_text(
                totals.get("returned_base_quantity", Decimal("0")))
            row["returned_net_credit_minor"] = int(totals.get("returned_net_credit_minor", 0))
            row["commission_reversal_minor"] = int(totals.get("commission_reversal_minor", 0))
            row["owner_payable_reversal_minor"] = int(totals.get("owner_payable_reversal_minor", 0))
            row["shop_margin_reversal_minor"] = int(totals.get("shop_margin_reversal_minor", 0))
            row["returned_disposition_summary"] = (
                return_stock_state_summary(
                    disposition_allocations_by_entry.get(key, ()), "قرنطینه",
                    row.get("base_unit_name_snapshot", ""))
                if Decimal(str(totals.get("returned_base_quantity", Decimal("0")))) > 0 else "—"
            )
            row["revision_sold_qty_delta"] = _decimal_text(revision.get("sold_qty_delta", Decimal("0")))
            row["revision_allocated_net_delta_minor"] = int(revision.get("allocated_net_delta", 0))
            row["revision_commission_delta_minor"] = int(revision.get("commission_delta", 0))
            row["revision_owner_payable_delta_minor"] = int(revision.get("owner_payable_delta", 0))
            row["revision_shop_margin_delta_minor"] = int(revision.get("shop_margin_delta", 0))
            row["net_allocated_net_sale_minor"] = (int(row["allocated_net_sale_minor"])
                - row["returned_net_credit_minor"] + row["revision_allocated_net_delta_minor"])
            row["net_commission_amount_minor"] = (int(row["commission_amount_minor"])
                + row["commission_reversal_minor"] + row["revision_commission_delta_minor"])
            row["net_owner_payable_minor"] = (int(row["owner_payable_minor"])
                + row["owner_payable_reversal_minor"] + row["revision_owner_payable_delta_minor"])
            row["net_shop_margin_minor"] = (int(row["shop_margin_minor"])
                + row["shop_margin_reversal_minor"] + row["revision_shop_margin_delta_minor"])
            net_sold = (Decimal(str(row["sold_base_quantity"]))
                - Decimal(str(row["returned_base_quantity"]))
                + Decimal(str(row["revision_sold_qty_delta"])))
            row["net_sold_base_quantity"] = _decimal_text(net_sold)
            original_sold = Decimal(str(row["sold_base_quantity"] or "0"))
            original_commission_qty = Decimal(str(row.get("commission_quantity") or "0"))
            row["net_commission_quantity"] = _decimal_text(
                original_commission_qty * net_sold / original_sold if original_sold else Decimal("0")
            )
            # Split the invoice line's pre-discount gross amount by the exact
            # base-quantity share attributed to this source. The owner-facing
            # report derives discounts/returns from gross minus adjusted net.
            try:
                line_base_qty = Decimal(str(row.get("invoice_line_base_quantity") or "0"))
                source_qty = Decimal(str(row.get("sold_base_quantity") or "0"))
                line_gross = int(row.get("invoice_line_gross_minor") or 0)
                if line_base_qty > 0:
                    allocated_gross = int((Decimal(line_gross) * source_qty / line_base_qty).quantize(
                        Decimal("1"), rounding=ROUND_HALF_UP))
                else:
                    allocated_gross = int(row.get("allocated_net_sale_minor") or 0)
                row["allocated_gross_minor"] = allocated_gross
                row["discount_and_returns_minor"] = allocated_gross - int(
                    row.get("net_allocated_net_sale_minor", row.get("allocated_net_sale_minor", 0)) or 0)
            except (InvalidOperation, TypeError, ValueError, ZeroDivisionError):
                row["allocated_gross_minor"] = int(row.get("allocated_net_sale_minor") or 0)
                row["discount_and_returns_minor"] = 0
        if str(search or "").strip():
            rows = [row for row in rows if search_matches(search, row.get("owner_name_snapshot"),
                    row.get("invoice_no_snapshot"), row.get("customer_name_snapshot"),
                    row.get("product_name_snapshot"), row.get("source_document_no_snapshot"),
                    row.get("cargo_mark_snapshot"), row.get("invoice_warehouse_name_snapshot"))]
        return rows

    def owner_commission_summary(self, owner_party_id=""):
        rows = self.list_owner_commission_entries(owner_party_id)
        totals = {"sold_base_quantity": Decimal("0"), "net_sales_minor": 0,
                  "commission_minor": 0, "owner_payable_minor": 0, "shop_margin_minor": 0}
        for row in rows:
            totals["sold_base_quantity"] += Decimal(str(row.get("net_sold_base_quantity", row["sold_base_quantity"])))
            totals["net_sales_minor"] += int(row.get("net_allocated_net_sale_minor", row["allocated_net_sale_minor"]))
            totals["commission_minor"] += int(row.get("net_commission_amount_minor", row["commission_amount_minor"]))
            totals["owner_payable_minor"] += int(row.get("net_owner_payable_minor", row["owner_payable_minor"]))
            totals["shop_margin_minor"] += int(row.get("net_shop_margin_minor", row["shop_margin_minor"]))
        totals["entries"] = len(rows)
        return totals

    @diagnostic_timed("sales", "confirm_invoice", threshold_ms=200)
    @guard_document('sales_invoices', 'invoice_id', SalesValidationError)
    def confirm_invoice(self, invoice_id, actor_user_id, allow_negative_margin=False):
        now = _now()
        invoice = self.database.connection.execute("SELECT * FROM sales_invoices WHERE id=?", (str(invoice_id),)).fetchone()
        if not invoice:
            raise SalesValidationError("فاکتور فروش پیدا نشد.")
        if invoice["status"] != "پیش‌نویس":
            raise SalesValidationError("فقط پیش‌نویس فروش قابل قطعی‌سازی است.")
        lines = self.database.connection.execute("SELECT * FROM sales_invoice_lines WHERE invoice_id=? AND line_no>0 ORDER BY line_no", (str(invoice_id),)).fetchall()
        if not lines:
            raise SalesValidationError("فاکتور فروش ردیف ندارد.")
        self._validate_invoice_allocations(invoice_id, lines, invoice["warehouse_id"])
        # Read back the enriched source/contract snapshots persisted by validation.
        lines = self.database.connection.execute(
            "SELECT * FROM sales_invoice_lines WHERE invoice_id=? AND line_no>0 ORDER BY line_no", (str(invoice_id),)
        ).fetchall()
        with self.database.transaction() as conn:
            current = conn.execute("SELECT * FROM sales_invoices WHERE id=?", (str(invoice_id),)).fetchone()
            if not current or current["status"] != "پیش‌نویس":
                raise SalesValidationError("فاکتور در همین زمان تغییر وضعیت داده است؛ فهرست را به‌روزرسانی کنید.")
            # Owner and broker commission accrual events are committed atomically with invoice confirmation.
            for row in lines:
                allocations = json.loads(row["allocations_json"] or "[]")
                self._create_commission_entries(conn, current, row, allocations, actor_user_id,
                                                allow_negative_margin=bool(allow_negative_margin))
            self._create_broker_accrual(conn, current, lines, actor_user_id, now)
            conn.execute("UPDATE sales_invoices SET status='تأییدشده',inventory_sync_status='در انتظار ثبت',confirmed_at=?,confirmed_by_user_id=?,updated_at=?,updated_by_user_id=? WHERE id=?",
                         (now, str(actor_user_id), now, str(actor_user_id), str(invoice_id)))
            for row in lines:
                allocations = json.loads(row["allocations_json"] or "[]")
                for allocation in allocations:
                    payload = {"source_id": allocation["source_id"],
                               "base_quantity": allocation["base_quantity"],
                               "sales_no": current["document_no"], "sales_line_id": row["id"],
                               "customer_party_id": current["customer_party_id"],
                               "customer_name": current["customer_name_snapshot"],
                               "warehouse_id": current["warehouse_id"],
                               "warehouse_name": current["warehouse_name_snapshot"],
                               "actor_user_id": str(actor_user_id)}
                    conn.execute("INSERT INTO sales_outbox(id,event_type,reference_id,reference_line_id,payload_json,status,created_at) VALUES(?,'خروج فروش',?,?,?,'در انتظار',?)",
                                 (_id(), str(invoice_id), row["id"], json.dumps(payload, ensure_ascii=False), now))
            self._audit(conn, "فاکتور فروش", invoice_id, actor_user_id, "قطعی‌سازی", {"document_no": current["document_no"]}, now)
        self.sync_pending_inventory(actor_user_id=actor_user_id)
        try:
            self.sync_broker_accounting_outbox(actor_user_id)
        except Exception:
            # The invoice stays confirmed; the durable accounting outbox retains the failure for retry.
            pass
        return self.get_invoice(invoice_id)

    def _validate_unpaid_sales_stock_removal(self, invoice, outbox_rows):
        """Preflight source traceability so removing a sale cannot erase later stock use."""
        if self.inventory_service is None:
            raise SalesValidationError("دفتر انبار برای حذف ایمن فاکتور در دسترس نیست؛ حذف متوقف شد.")
        if not outbox_rows:
            raise SalesValidationError("رویدادهای خروج موجودی این فاکتور پیدا نشد؛ برای جلوگیری از مغایرت حذف متوقف شد.")
        inv_conn = self.inventory_service.database.connection
        posted_events, pending_ids, valuation_keys = [], [], []
        original_ledger_by_source = {}
        line_ids = [str(line.get("id") or "") for line in (invoice.get("lines") or ()) if line.get("id")]
        current_line_ids = set(line_ids)
        current_event_lines = set()
        for event in outbox_rows:
            event = dict(event)
            event_id = str(event.get("id") or "")
            mapping = inv_conn.execute(
                "SELECT source_id,ledger_id,event_type FROM inventory_external_events WHERE external_event_id=?",
                (event_id,),
            ).fetchone()
            if not mapping:
                if str(event.get("status") or "") == "ثبت‌شده":
                    raise SalesValidationError("یک خروج موجودی در فهرست ثبت‌شده است ولی سند متناظر انبار پیدا نشد؛ ابتدا مغایرت دفتر انبار را بررسی کنید.")
                pending_ids.append(event_id)
                continue
            ledger = inv_conn.execute("SELECT * FROM inventory_ledger WHERE id=?", (str(mapping["ledger_id"]),)).fetchone()
            source = inv_conn.execute("SELECT * FROM inventory_sources WHERE id=?", (str(mapping["source_id"]),)).fetchone()
            if (not ledger or str(ledger["event_type"] or "") != "فروش"
                    or str(mapping["event_type"] or "") != "فروش"):
                raise SalesValidationError("رویداد موجودی فاکتور با سند فروش متناظر نیست؛ حذف متوقف شد.")
            if not source or str(source["source_status"] or "") != "فعال":
                raise SalesValidationError("منبع موجودی این فاکتور دیگر فعال نیست؛ حذف ایمن ممکن نیست.")
            posted_events.append(event)
            current_event_lines.add(str(event.get("reference_line_id") or ""))
            original_ledger_by_source.setdefault(str(mapping["source_id"]), set()).add(str(ledger["id"]))
            valuation_keys.extend(["sale:" + event_id, "sale:" + event_id + ":layer:%"])
        # Every current invoice line with a source allocation must have an outbox row.
        # Older revision rows are retained for audit and are allowed as historical rows.
        for line in (invoice.get("lines") or ()):
            line_id = str(line.get("id") or "")
            try:
                allocations = json.loads(line.get("allocations_json") or "[]") if isinstance(line.get("allocations_json"), str) else (line.get("allocations") or [])
            except (TypeError, ValueError):
                allocations = line.get("allocations") or []
            if allocations and line_id not in current_event_lines:
                raise SalesValidationError("برای یکی از ردیف‌های فاکتور رویداد خروج موجودی کامل نیست؛ حذف متوقف شد.")
        document_no = str(invoice.get("document_no") or "")
        # Any later non-inbound movement on the same traceable source means the source
        # has been used by a later operation. Block rather than silently reshuffle lots.
        for source_id, own_ledger_ids in original_ledger_by_source.items():
            rows = inv_conn.execute(
                "SELECT id,event_type,details_json FROM inventory_ledger WHERE source_id=? ORDER BY occurred_at,id",
                (source_id,),
            ).fetchall()
            for row in rows:
                row_id = str(row["id"] or "")
                event_type = str(row["event_type"] or "")
                if row_id in own_ledger_ids or event_type.startswith("ورود"):
                    continue
                try:
                    details = json.loads(row["details_json"] or "{}")
                except (TypeError, ValueError):
                    details = {}
                same_invoice_history = (
                    event_type == "فروش" and str(details.get("sales_no") or "") == document_no
                ) or (
                    event_type in ("اصلاح فاکتور فروش", "برگشت زنجیره برگشت فروش") and
                    (str(details.get("sales_invoice_id") or "") == str(invoice.get("id") or "")
                     or str(details.get("sales_no") or "") == document_no)
                ) or (
                    event_type == "برگشت از فروش" and str(details.get("sales_no") or "") == document_no
                )
                if same_invoice_history:
                    continue
                raise SalesValidationError(
                    "منبع یک ردیف این فاکتور در عملیات بعدی استفاده شده است ({}). برای حفظ ردیابی موجودی، ابتدا اسناد وابسته را تعیین تکلیف کنید.".format(event_type or "گردش ناشناخته")
                )
        return posted_events, pending_ids, sorted(set(valuation_keys)), line_ids

    @guard_document('sales_invoices', 'invoice_id', SalesValidationError)
    def delete_unpaid_invoice(self, invoice_id, actor_user_id, reason="حذف فاکتور بدون پرداخت بنا به درخواست کاربر",
                              allow_settled_chain_purge=False):
        """Remove an unpaid sale from active lists while retaining audit/ledger history."""
        reason = normalize_persian_display(reason or "").strip()
        if len(reason) < 5:
            raise SalesValidationError("علت حذف فاکتور باید حداقل پنج نویسه باشد.")
        if allow_settled_chain_purge:
            checker = getattr(self.accounting_service, "is_system_owner", None)
            if not callable(checker) or not checker(str(actor_user_id or "")):
                raise SalesValidationError("حذف فاکتور دارای پرداخت یا دریافت فقط از مسیر حذف زنجیره‌ای مدیر اصلی مجاز است.")
        invoice = self.get_invoice(invoice_id)
        if not invoice or invoice.get("is_deleted"):
            raise SalesValidationError("فاکتور پیدا نشد یا قبلاً از فهرست فعال خارج شده است.")
        if invoice.get("status") == "پیش‌نویس":
            return self.delete_draft(invoice_id, actor_user_id)
        if invoice.get("status") != "تأییدشده":
            raise SalesValidationError("فقط فاکتور پیش‌نویس یا فاکتور قطعیِ بدون پرداخت قابل حذف است.")
        if self.accounting_service is None:
            raise SalesValidationError("سرویس دفترکل برای بررسی پرداخت و برگشت اسناد آماده نیست؛ حذف متوقف شد.")
        if (not allow_settled_chain_purge and self.database.connection.execute(
                "SELECT 1 FROM sales_returns WHERE sales_invoice_id=? LIMIT 1", (str(invoice_id),)).fetchone()):
            raise SalesValidationError("برای این فاکتور برگشت از فروش ثبت شده است؛ حذف زنجیره‌ای مدیر اصلی لازم است.")
        if (not allow_settled_chain_purge and self.database.connection.execute(
                "SELECT 1 FROM sales_delivery_notes WHERE sales_invoice_id=? LIMIT 1", (str(invoice_id),)).fetchone()):
            raise SalesValidationError("برای این فاکتور حواله تحویل صادر شده است؛ حذف کامل مدیر اصلی لازم است.")
        if self.database.connection.execute(
                "SELECT 1 FROM sales_proformas WHERE converted_invoice_id=? AND status='تبدیل‌شده' LIMIT 1",
                (str(invoice_id),)).fetchone():
            # The proforma remains historical and is not deleted; a converted source is safe to retain.
            pass
        outbox_rows = [dict(row) for row in self.database.connection.execute(
            "SELECT * FROM sales_outbox WHERE reference_id=? ORDER BY created_at,id", (str(invoice_id),)).fetchall()]
        posted_events, pending_ids, valuation_keys, line_ids = self._validate_unpaid_sales_stock_removal(invoice, outbox_rows)
        commission_entries = [dict(row) for row in self.list_owner_commission_entries()
                              if str(row.get("invoice_id") or "") == str(invoice_id)]
        owner_ids = sorted({str(row.get("owner_party_id") or "") for row in commission_entries if row.get("owner_party_id")})
        commission_ids = sorted({str(row.get("id") or "") for row in commission_entries if row.get("id")})
        check = self.accounting_service.check_invoice_removal(
            "sales_invoice", str(invoice_id), valuation_event_keys=valuation_keys,
            related_line_ids=line_ids, owner_party_ids=owner_ids, commission_entry_ids=commission_ids,
            allow_settled_chain_purge=allow_settled_chain_purge, actor_user_id=actor_user_id)
        if not check.get("allowed"):
            raise SalesValidationError(check.get("reason") or "حذف فاکتور از نظر پرداخت یا دفترکل مجاز نیست.")
        # First reverse physical stock (with immutable, idempotent compensation rows),
        # then reverse posted finance journals. Both operations can be retried safely
        # if a later step is interrupted.
        if posted_events:
            self.inventory_service.reverse_sales_invoice_stock(
                str(invoice_id), posted_events, str(actor_user_id), reason, "delete-unpaid:" + str(invoice_id),
            )
        self.accounting_service.reverse_unpaid_invoice_journals(
            "sales_invoice", str(invoice_id), invoice.get("document_no") or "", valuation_keys,
            line_ids, str(actor_user_id), reason, owner_party_ids=owner_ids, commission_entry_ids=commission_ids,
            allow_settled_chain_purge=allow_settled_chain_purge,
        )
        now = _now()
        revision_id = "delete-unpaid:" + str(invoice_id)
        with self.database.transaction() as conn:
            current = conn.execute("SELECT status,is_deleted,document_no FROM sales_invoices WHERE id=?",
                                   (str(invoice_id),)).fetchone()
            if not current or current["is_deleted"]:
                raise SalesValidationError("فاکتور هم‌زمان حذف شده یا دیگر در دسترس نیست؛ فهرست را تازه‌سازی کنید.")
            if current["status"] != "تأییدشده":
                raise SalesValidationError("وضعیت فاکتور در حین حذف تغییر کرده است؛ فهرست را تازه‌سازی کنید.")
            # Reverse net owner commission accruals with immutable adjustments. The
            # same revision/source key prevents duplicate compensation on retry.
            existing_adjustments = {(str(row[0]), str(row[1])) for row in conn.execute(
                "SELECT invoice_line_id,source_id FROM sales_commission_revision_adjustments WHERE invoice_id=? AND revision_id=?",
                (str(invoice_id), revision_id)).fetchall()}
            for entry in commission_entries:
                key = (str(entry.get("invoice_line_id") or ""), str(entry.get("source_id") or ""))
                if key in existing_adjustments:
                    continue
                sold = Decimal(str(entry.get("net_sold_base_quantity", entry.get("sold_base_quantity", "0")) or "0"))
                allocated = int(entry.get("net_allocated_net_sale_minor", entry.get("allocated_net_sale_minor", 0)) or 0)
                commission = int(entry.get("net_commission_amount_minor", entry.get("commission_amount_minor", 0)) or 0)
                payable = int(entry.get("net_owner_payable_minor", entry.get("owner_payable_minor", 0)) or 0)
                margin = int(entry.get("net_shop_margin_minor", entry.get("shop_margin_minor", 0)) or 0)
                if not any((sold, allocated, commission, payable, margin)):
                    continue
                conn.execute("""INSERT INTO sales_commission_revision_adjustments(
                    id,invoice_id,revision_id,invoice_line_id,source_id,owner_party_id,owner_name_snapshot,
                    reversed_sold_base_quantity,allocated_net_sale_delta_minor,commission_delta_minor,
                    owner_payable_delta_minor,shop_margin_delta_minor,currency,reason,created_at,actor_user_id
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (_id(), str(invoice_id), revision_id, key[0], key[1], str(entry.get("owner_party_id") or ""),
                     str(entry.get("owner_name_snapshot") or ""), format(-sold, "f"), -allocated, -commission, -payable, -margin,
                     str(entry.get("currency") or invoice.get("base_currency") or "IRT"), reason, now, str(actor_user_id)))
            self._reverse_broker_invoice_entries(conn, invoice_id, "invoice_deleted", revision_id,
                                                 str(current["document_no"] or ""), reason, actor_user_id, now)
            conn.execute("""UPDATE sales_invoices SET status='لغوشده',is_deleted=1,deleted_at=?,deleted_by_user_id=?,
                cancelled_at=?,cancelled_by_user_id=?,cancellation_reason=?,inventory_sync_status='بدون نیاز',
                updated_at=?,updated_by_user_id=? WHERE id=?""",
                (now, str(actor_user_id), now, str(actor_user_id), reason, now, str(actor_user_id), str(invoice_id)))
            conn.execute("""UPDATE sales_outbox SET status='لغوشده با حذف فاکتور',last_error=?,processed_at=COALESCE(processed_at,?)
                WHERE reference_id=? AND status<>'ثبت‌شده'""",
                ("لغو شد؛ فاکتور بدون پرداخت حذف شده است.", now, str(invoice_id)))
            self._audit(conn, "فاکتور فروش", invoice_id, actor_user_id, "حذف فاکتور بدون پرداخت",
                        {"document_no": current["document_no"], "reason": reason, "soft_delete": True,
                         "reversed_inventory_events": [str(event.get("id") or "") for event in posted_events],
                         "cancelled_pending_events": pending_ids, "accounting_reversals": int(check.get("active_journal_ids") is not None)}, now)
        try:
            self.sync_broker_accounting_outbox(actor_user_id)
        except Exception:
            pass
        result = self.get_invoice(invoice_id)
        # The owner subledger is derived from immutable commission entries plus the
        # adjustment table. If this secondary sync fails, leave a durable warning
        # but do not pretend the completed deletion itself failed.
        try:
            self.accounting_service._sync_owner_commissions(self, str(actor_user_id), self.consignment_service)
        except Exception as exc:
            if result is not None:
                result["removal_warning"] = "فاکتور حذف شد، اما همگام‌سازی ماندهٔ حق‌العمل کامل نشد: {}".format(str(exc)[:300])
        if result is not None:
            result["removed_from_active_list"] = True
        return result or True

    @guard_document('sales_invoices', 'invoice_id', SalesValidationError)
    def delete_draft(self, invoice_id, actor_user_id):
        """Soft-delete only a sales draft; confirmed invoices remain immutable."""
        now = _now()
        with self.database.transaction() as conn:
            row = conn.execute("SELECT status,is_deleted,document_no FROM sales_invoices WHERE id=?", (str(invoice_id),)).fetchone()
            if not row or row["is_deleted"]:
                raise SalesValidationError("پیش‌نویس فاکتور پیدا نشد یا قبلاً حذف شده است.")
            if row["status"] != "پیش‌نویس":
                raise SalesValidationError("فاکتور قطعی قابل حذف نیست؛ برای اصلاح آن باید از فرایند ابطال استفاده شود.")
            conn.execute("UPDATE sales_invoices SET is_deleted=1,deleted_at=?,deleted_by_user_id=?,updated_at=?,updated_by_user_id=? WHERE id=?",
                         (now, str(actor_user_id), now, str(actor_user_id), str(invoice_id)))
            self._audit(conn, "فاکتور فروش", invoice_id, actor_user_id, "حذف پیش‌نویس", {"document_no": row["document_no"], "soft_delete": True}, now)
        return True

    @guard_document('sales_invoices', 'invoice_id', SalesValidationError)
    def cancel_draft(self, invoice_id, actor_user_id, reason):
        reason = normalize_persian_display(reason or "").strip()
        if len(reason) < 5:
            raise SalesValidationError("علت لغو پیش‌نویس باید حداقل پنج نویسه باشد.")
        now = _now()
        with self.database.transaction() as conn:
            row = conn.execute("SELECT * FROM sales_invoices WHERE id=?", (str(invoice_id),)).fetchone()
            if not row or row["status"] != "پیش‌نویس":
                raise SalesValidationError("فقط پیش‌نویس فروش قابل لغو است؛ فاکتور قطعی با حذف ساده اصلاح نمی‌شود.")
            conn.execute("UPDATE sales_invoices SET status='لغوشده',cancelled_at=?,cancelled_by_user_id=?,cancellation_reason=?,updated_at=?,updated_by_user_id=? WHERE id=?",
                         (now, str(actor_user_id), reason, now, str(actor_user_id), str(invoice_id)))
            self._audit(conn, "فاکتور فروش", invoice_id, actor_user_id, "لغو پیش‌نویس", {"reason": reason}, now)
        return self.get_invoice(invoice_id)

    def _sync_event(self, event, actor_user_id=None):
        payload = json.loads(event["payload_json"])
        result = self.inventory_service.issue_sale_quantity(
            payload["source_id"], payload["warehouse_id"], payload["warehouse_name"],
            payload["base_quantity"], payload["sales_no"], payload["sales_line_id"],
            payload["customer_party_id"], payload["customer_name"],
            actor_user_id or payload.get("actor_user_id", "system"), idempotency_key=event["id"])
        with self.database.transaction() as conn:
            conn.execute("UPDATE sales_outbox SET status='ثبت‌شده',attempts=attempts+1,last_error='',processed_at=? WHERE id=?",
                         (_now(), event["id"]))
            self._refresh_sync_status(conn, event["reference_id"])
        return result

    def _refresh_sync_status(self, conn, reference_id):
        pending = conn.execute("SELECT COUNT(*) FROM sales_outbox WHERE reference_id=? AND status NOT IN ('ثبت‌شده','لغوشده با حذف فاکتور')", (str(reference_id),)).fetchone()[0]
        conn.execute("UPDATE sales_invoices SET inventory_sync_status=? WHERE id=?",
                     ("ثبت‌شده" if pending == 0 else "در انتظار ثبت", str(reference_id)))

    def sync_pending_inventory(self, actor_user_id="system"):
        events = self.database.connection.execute("SELECT * FROM sales_outbox WHERE status NOT IN ('ثبت‌شده','لغوشده با حذف فاکتور') ORDER BY created_at,id").fetchall()
        return_events = self.database.connection.execute("SELECT * FROM sales_return_outbox WHERE status<>'ثبت‌شده' ORDER BY created_at,id").fetchall()
        processed, failed = 0, []
        failed_return_ids = []
        for event, is_return in [(row, False) for row in events] + [(row, True) for row in return_events]:
            try:
                if is_return:
                    self._sync_return_event(event, actor_user_id)
                else:
                    self._sync_event(event, actor_user_id)
                processed += 1
            except Exception as exc:
                message = normalize_persian_display(str(exc))[:500]
                table = "sales_return_outbox" if is_return else "sales_outbox"
                with self.database.transaction() as conn:
                    conn.execute("UPDATE {} SET attempts=attempts+1,last_error=? WHERE id=?".format(table),
                                 (message, event["id"]))
                    if is_return:
                        pending = conn.execute("SELECT COUNT(*) FROM sales_return_outbox WHERE reference_id=? AND status<>'ثبت‌شده'",
                                                (str(event["reference_id"]),)).fetchone()[0]
                        conn.execute("UPDATE sales_returns SET inventory_sync_status=? WHERE id=?",
                                     ("ثبت‌شده" if pending == 0 else "در انتظار ثبت", str(event["reference_id"])))
                    else:
                        self._refresh_sync_status(conn, event["reference_id"])
                failed.append({"event_id": event["id"], "error": message})
                if is_return:
                    failed_return_ids.append(str(event["id"]))
        valuation_result = {"processed": 0, "failed": [], "pending": 0}
        sync_valuation = getattr(self.inventory_service, "sync_pending_valuation", None)
        if callable(sync_valuation):
            try:
                valuation_result = sync_valuation(actor_user_id=actor_user_id)
            except Exception as exc:
                # Cost synchronization is deliberately reported separately and
                # must never turn a successfully posted physical sale back into
                # an inventory-sync failure.
                valuation_result = {"processed": 0,
                                    "failed": [{"error": normalize_persian_display(str(exc))[:500]}],
                                    "pending": -1}
        # Returns may initially wait for a sale valuation that is replayed later
        # in this same pass. Retry only return events that failed above, and only
        # when valuation replay actually posted something; idempotency keys keep
        # the cross-database operation safe across interruption/restart.
        if int(valuation_result.get("processed", 0) or 0) > 0 and failed_return_ids:
            for return_event_id in failed_return_ids:
                current = self.database.connection.execute(
                    "SELECT * FROM sales_return_outbox WHERE id=? AND status<>'ثبت‌شده'",
                    (return_event_id,),
                ).fetchone()
                if not current:
                    continue
                try:
                    self._sync_return_event(current, actor_user_id)
                    processed += 1
                    failed = [item for item in failed if str(item.get("event_id")) != return_event_id]
                except Exception as exc:
                    message = normalize_persian_display(str(exc))[:500]
                    with self.database.transaction() as conn:
                        conn.execute("UPDATE sales_return_outbox SET attempts=attempts+1,last_error=? WHERE id=?",
                                     (message, return_event_id))
                    for item in failed:
                        if str(item.get("event_id")) == return_event_id:
                            item["error"] = message
        return {"processed": processed, "failed": failed, "valuation": valuation_result}

    def retry_inventory_sync(self, actor_user_id="system"):
        return self.sync_pending_inventory(actor_user_id)

    def list_customer_ranking_rows(self, start_date="", end_date="", currency=""):
        """Return aggregated, read-only sales ranking rows for the customer report.

        This belongs in the service layer rather than the UI: the application
        intentionally hides raw database/connection attributes behind its
        module-gated service proxy.  ``list_`` also ensures this operation is
        classified as a read by that proxy.
        """
        clauses = ["COALESCE(is_deleted,0)=0", "status=?"]
        args = ["تأییدشده"]
        if start_date:
            clauses.append("gregorian_date>=?")
            args.append(str(start_date))
        if end_date:
            clauses.append("gregorian_date<=?")
            args.append(str(end_date))
        if currency in ("IRR", "IRT"):
            clauses.append("base_currency=?")
            args.append(currency)
        elif currency:
            raise ValueError("واحد پول برای گزارش رتبه‌بندی معتبر نیست.")
        sales_sql = (
            "SELECT customer_party_id, MAX(customer_name_snapshot) AS customer_name_snapshot, "
            "base_currency, COUNT(*) AS invoice_count, SUM(final_amount_minor) AS gross_amount, "
            "MAX(gregorian_date) AS last_purchase FROM sales_invoices WHERE "
            + " AND ".join(clauses)
            + " GROUP BY customer_party_id, base_currency"
        )
        rows = self.database.connection.execute(sales_sql, args).fetchall()
        result = {}
        for row in rows:
            key = (str(row["customer_party_id"] or ""), str(row["base_currency"] or ""))
            gross = int(row["gross_amount"] or 0)
            result[key] = {
                "customer_id": key[0],
                "customer": str(row["customer_name_snapshot"] or ""),
                "currency": key[1],
                "invoices": int(row["invoice_count"] or 0),
                "gross": gross,
                "returns": 0,
                "net": gross,
                "last": row["last_purchase"] or "",
            }

        return_clauses = ["status=?"]
        return_args = ["تأییدشده"]
        if start_date:
            return_clauses.append("gregorian_date>=?")
            return_args.append(str(start_date))
        if end_date:
            return_clauses.append("gregorian_date<=?")
            return_args.append(str(end_date))
        if currency in ("IRR", "IRT"):
            return_clauses.append("base_currency=?")
            return_args.append(currency)
        return_sql = (
            "SELECT customer_party_id, MAX(customer_name_snapshot) AS customer_name_snapshot, "
            "base_currency, SUM(customer_credit_minor) AS return_amount FROM sales_returns WHERE "
            + " AND ".join(return_clauses)
            + " GROUP BY customer_party_id, base_currency"
        )
        for row in self.database.connection.execute(return_sql, return_args).fetchall():
            key = (str(row["customer_party_id"] or ""), str(row["base_currency"] or ""))
            if key not in result:
                result[key] = {
                    "customer_id": key[0],
                    "customer": str(row["customer_name_snapshot"] or ""),
                    "currency": key[1],
                    "invoices": 0,
                    "gross": 0,
                    "returns": 0,
                    "net": 0,
                    "last": "",
                }
            refund = int(row["return_amount"] or 0)
            result[key]["returns"] = refund
            result[key]["net"] = int(result[key]["gross"]) - refund
        return list(result.values())

    def list_customer_club_wallet_spend_rows(self):
        """List invoice snapshots used to reconcile club discount-wallet spends.

        Include inactive/draft rows as well: when an invoice is cancelled, soft-deleted,
        or revised, the independent wallet ledger must receive a compensating event.
        """
        rows = self.database.connection.execute(
            """SELECT id AS invoice_id, customer_party_id AS customer_id,
                      customer_name_snapshot AS customer, base_currency AS currency,
                      COALESCE(customer_club_discount_minor,0) AS discount_amount_minor,
                      status, COALESCE(is_deleted,0) AS is_deleted, document_no,
                      COALESCE(confirmed_by_user_id,'') AS actor
               FROM sales_invoices ORDER BY created_at,id"""
        ).fetchall()
        return [dict(row) for row in rows]

    def list_customer_club_credit_spend_rows(self):
        """List invoice snapshots for reconciling club purchase-credit applications."""
        rows = self.database.connection.execute(
            """SELECT id AS invoice_id, customer_party_id AS customer_id,
                      customer_name_snapshot AS customer, base_currency AS currency,
                      COALESCE(customer_club_credit_minor,0) AS credit_amount_minor,
                      status, COALESCE(is_deleted,0) AS is_deleted, document_no,
                      COALESCE(confirmed_by_user_id,'') AS actor
               FROM sales_invoices ORDER BY created_at,id"""
        ).fetchall()
        return [dict(row) for row in rows]

    def list_customer_club_point_rows(self):
        """List confirmed invoice-level sales for loyalty-point settlement.

        Net points eligibility is based on the confirmed invoice amount less its
        approved returns.  A row is marked settled only when its accounting source
        document and active receivable journal exist and the ledger reports zero
        open balance.  Missing or inconsistent accounting evidence fails closed:
        the points remain pending rather than becoming spendable prematurely.
        """
        invoices = [dict(row) for row in self.database.connection.execute(
            """SELECT id,customer_party_id,customer_name_snapshot,base_currency,
                      final_amount_minor,gregorian_date
               FROM sales_invoices
               WHERE COALESCE(is_deleted,0)=0 AND status=?
               ORDER BY gregorian_date,created_at,id""",
            ("تأییدشده",),
        ).fetchall()]
        if not invoices:
            return []

        invoice_by_id = {str(row.get("id") or ""): row for row in invoices}
        return_totals = {}
        return_rows = self.database.connection.execute(
            """SELECT sales_invoice_id,base_currency,
                      COALESCE(SUM(customer_credit_minor),0) AS return_amount
               FROM sales_returns WHERE status=? GROUP BY sales_invoice_id,base_currency""",
            ("تأییدشده",),
        ).fetchall()
        for item in return_rows:
            invoice_id = str(item["sales_invoice_id"] or "")
            invoice = invoice_by_id.get(invoice_id)
            if not invoice:
                continue
            currency = str(item["base_currency"] or "")
            if currency != str(invoice.get("base_currency") or ""):
                raise ValueError(
                    "واحد پول برگشت فروش با فاکتور اصلی یکسان نیست؛ امتیازدهی متوقف شد تا سوابق بررسی شوند."
                )
            return_totals[invoice_id] = return_totals.get(invoice_id, 0) + int(item["return_amount"] or 0)

        # First confirm which invoice IDs have a matching source document and an
        # active original/revision receivable journal. Do not treat a missing
        # journal as settled merely because a balance query would return zero.
        settled_ids = set()
        accounting = getattr(self, "accounting_service", None)
        accounting_db = getattr(accounting, "database", None) if accounting is not None else None
        accounting_conn = getattr(accounting_db, "connection", None) if accounting_db is not None else None
        balance_reader = getattr(accounting, "get_open_document_balances", None) if accounting is not None else None
        if accounting_conn is not None and callable(balance_reader):
            candidates = {}
            invoice_ids = [str(row.get("id") or "") for row in invoices if row.get("id")]
            for offset in range(0, len(invoice_ids), 400):
                chunk = invoice_ids[offset:offset + 400]
                placeholders = ",".join("?" for _ in chunk)
                sources = accounting_conn.execute(
                    """SELECT document_id,currency_code FROM accounting_source_documents
                       WHERE document_type='sales_invoice' AND document_id IN ({})""".format(placeholders),
                    chunk,
                ).fetchall()
                source_currencies = {str(row["document_id"]): str(row["currency_code"] or "") for row in sources}
                active_journals = accounting_conn.execute(
                    """SELECT DISTINCT j.source_id FROM accounting_journals j
                       WHERE j.source_module='sales'
                         AND j.source_type IN ('receivable_invoice','receivable_invoice_revision')
                         AND j.status='posted' AND j.source_id IN ({})
                         AND NOT EXISTS (
                             SELECT 1 FROM accounting_journals r WHERE r.reversal_of_journal_id=j.id
                         )""".format(placeholders),
                    chunk,
                ).fetchall()
                active_ids = {str(row["source_id"] or "") for row in active_journals}
                for invoice in invoices[offset:offset + 400]:
                    invoice_id = str(invoice.get("id") or "")
                    currency = str(invoice.get("base_currency") or "")
                    if (invoice_id in active_ids and source_currencies.get(invoice_id) == currency
                            and int(invoice.get("final_amount_minor") or 0) > 0):
                        candidates.setdefault(currency, []).append(invoice_id)
            for currency, ids in candidates.items():
                try:
                    open_balances = balance_reader("sales_invoice", ids, currency)
                except Exception:
                    # Accounting sync/evidence is incomplete; all affected rows stay pending.
                    continue
                for invoice_id in ids:
                    try:
                        if int(open_balances.get(invoice_id, -1)) == 0:
                            settled_ids.add(invoice_id)
                    except (TypeError, ValueError, AttributeError):
                        continue

        result = []
        for invoice in invoices:
            invoice_id = str(invoice.get("id") or "")
            gross = max(0, int(invoice.get("final_amount_minor") or 0))
            returned = max(0, int(return_totals.get(invoice_id, 0)))
            net = max(0, gross - returned)
            result.append({
                "invoice_id": invoice_id,
                "customer_id": str(invoice.get("customer_party_id") or ""),
                "customer": str(invoice.get("customer_name_snapshot") or ""),
                "currency": str(invoice.get("base_currency") or ""),
                "gross": gross,
                "returns": returned,
                "net": net,
                "settled": invoice_id in settled_ids,
                "date": str(invoice.get("gregorian_date") or ""),
            })
        return result

    def list_customer_club_product_target_rows(self):
        """List confirmed net product quantities for customer-club targets.

        This method is intentionally a public, read-only service API so the UI
        can read product-level sales through ModuleGatedServiceProxy without
        direct access to ``database``. It performs SELECTs only and never
        changes invoices, returns, inventory, or accounting records.
        """
        invoices = [dict(row) for row in self.database.connection.execute(
            """SELECT id FROM sales_invoices
               WHERE COALESCE(is_deleted,0)=0 AND status=?""",
            ("تأییدشده",),
        ).fetchall()]
        if not invoices:
            return []
        invoice_ids = {str(row.get("id") or "") for row in invoices}
        sold = {}
        for raw in self.database.connection.execute(
            """SELECT l.invoice_id,l.product_id,l.product_name_snapshot,
                      l.base_unit_id,l.base_unit_name_snapshot,l.base_quantity,
                      i.base_currency,i.gregorian_date,i.customer_party_id,
                      i.customer_name_snapshot,i.document_no
               FROM sales_invoice_lines l
               JOIN sales_invoices i ON i.id=l.invoice_id
               WHERE COALESCE(i.is_deleted,0)=0 AND i.status=?
               ORDER BY i.gregorian_date,i.created_at,l.line_no""",
            ("تأییدشده",),
        ).fetchall():
            row = dict(raw)
            invoice_id = str(row.get("invoice_id") or "")
            product_id = str(row.get("product_id") or "")
            if not invoice_id or invoice_id not in invoice_ids or not product_id:
                continue
            try:
                quantity = Decimal(str(row.get("base_quantity") or "0"))
            except (InvalidOperation, TypeError, ValueError):
                raise ValueError("مقدار پایهٔ یکی از ردیف‌های فروش معتبر نیست؛ هدف کالایی محاسبه نشد.")
            key = (invoice_id, product_id)
            item = sold.setdefault(key, {
                "invoice_id": invoice_id,
                "document_no": str(row.get("document_no") or "—"),
                "date": str(row.get("gregorian_date") or ""),
                "customer_id": str(row.get("customer_party_id") or ""),
                "customer": str(row.get("customer_name_snapshot") or "—"),
                "currency": str(row.get("base_currency") or ""),
                "product_id": product_id,
                "product": str(row.get("product_name_snapshot") or "—"),
                "base_unit_id": str(row.get("base_unit_id") or ""),
                "unit": str(row.get("base_unit_name_snapshot") or ""),
                "sold_quantity": Decimal("0"),
            })
            item["sold_quantity"] += quantity

        returned = {}
        for raw in self.database.connection.execute(
            """SELECT r.sales_invoice_id,rl.product_id,rl.returned_base_quantity
               FROM sales_returns r
               JOIN sales_return_lines rl ON rl.return_id=r.id
               JOIN sales_invoices i ON i.id=r.sales_invoice_id
               WHERE r.status=? AND COALESCE(i.is_deleted,0)=0 AND i.status=?""",
            ("تأییدشده", "تأییدشده"),
        ).fetchall():
            invoice_id = str(raw["sales_invoice_id"] or "")
            product_id = str(raw["product_id"] or "")
            try:
                quantity = Decimal(str(raw["returned_base_quantity"] or "0"))
            except (InvalidOperation, TypeError, ValueError):
                raise ValueError("مقدار پایهٔ یکی از برگشت‌های فروش معتبر نیست؛ هدف کالایی محاسبه نشد.")
            key = (invoice_id, product_id)
            returned[key] = returned.get(key, Decimal("0")) + quantity

        result = []
        for key, item in sold.items():
            net_quantity = max(Decimal("0"), item["sold_quantity"] - returned.get(key, Decimal("0")))
            if net_quantity <= 0:
                continue
            clean = dict(item)
            clean.pop("sold_quantity", None)
            clean["quantity"] = format(net_quantity, "f")
            result.append(clean)
        return result

    def list_owner_discount_invoice_ids(self, owner_party_id="", owner_name=""):
        """Return only non-deleted sales invoices that may carry discounts for one owner.

        The caller still validates the parsed allocations from each invoice. SQL text
        matching is only a candidate pre-filter, used to avoid opening every invoice
        (and every line/catalog record) when a cargo owner's statement is selected.
        """
        owner_id = str(owner_party_id or "").strip()
        name = str(owner_name or "").strip()
        needles = []
        params = []
        if owner_id:
            needles.append("instr(COALESCE(l.allocations_json,''), ?) > 0")
            params.append(owner_id)
        if name:
            needles.append("instr(COALESCE(l.allocations_json,''), ?) > 0")
            params.append(name)
        if not needles:
            return []
        sql = (
            "SELECT DISTINCT i.id FROM sales_invoices i "
            "JOIN sales_invoice_lines l ON l.invoice_id=i.id "
            "WHERE COALESCE(i.is_deleted,0)=0 "
            "AND i.status IN ('پیش‌نویس','تأییدشده','لغوشده') "
            "AND (COALESCE(l.line_discount_minor,0)>0 "
            "OR COALESCE(l.document_discount_allocated_minor,0)>0) "
            "AND (" + " OR ".join(needles) + ") "
            "ORDER BY i.gregorian_date DESC,i.created_at DESC,i.document_no DESC"
        )
        rows = self.database.connection.execute(sql, tuple(params)).fetchall()
        return [str(row[0]) for row in rows if row and row[0]]

    def list_owner_discount_documents(self, owner_party_id="", owner_name=""):
        """Fetch only discounted invoice-line snapshots potentially allocated to one owner.

        This bulk read replaces one full get_invoice() call per matching invoice in
        cargo-owner statements. It deliberately omits catalog lookups and unrelated
        invoice data, while leaving allocation identity validation to the caller.
        """
        owner_id = str(owner_party_id or "").strip()
        name = str(owner_name or "").strip()
        needles = []
        params = []
        if owner_id:
            needles.append("instr(COALESCE(l.allocations_json,''), ?) > 0")
            params.append(owner_id)
        if name:
            needles.append("instr(COALESCE(l.allocations_json,''), ?) > 0")
            params.append(name)
        if not needles:
            return []
        rows = self.database.connection.execute(
            """SELECT i.id AS invoice_id, i.document_no, i.jalali_date, i.base_currency, i.status,
                      l.product_name_snapshot, l.line_discount_minor,
                      l.document_discount_allocated_minor, l.allocations_json, l.line_no
               FROM sales_invoices i
               JOIN sales_invoice_lines l ON l.invoice_id=i.id
               WHERE COALESCE(i.is_deleted,0)=0
                 AND i.status IN ('پیش‌نویس','تأییدشده','لغوشده')
                 AND (COALESCE(l.line_discount_minor,0)>0
                      OR COALESCE(l.document_discount_allocated_minor,0)>0)
                 AND (""" + " OR ".join(needles) + ") "
                 "ORDER BY i.gregorian_date DESC,i.created_at DESC,i.document_no DESC,l.line_no",
            tuple(params),
        ).fetchall()
        documents = {}
        for raw in rows:
            row = dict(raw)
            invoice_id = str(row.get("invoice_id") or "")
            if not invoice_id:
                continue
            document = documents.get(invoice_id)
            if document is None:
                document = {
                    "id": invoice_id,
                    "document_no": row.get("document_no") or "",
                    "jalali_date": row.get("jalali_date") or "",
                    "base_currency": row.get("base_currency") or "IRT",
                    "status": row.get("status") or "",
                    "lines": [],
                }
                documents[invoice_id] = document
            try:
                allocations = json.loads(row.get("allocations_json") or "[]")
                if not isinstance(allocations, list):
                    allocations = []
            except (TypeError, ValueError):
                allocations = []
            document["lines"].append({
                "product_name_snapshot": row.get("product_name_snapshot") or "",
                "line_discount_minor": row.get("line_discount_minor") or 0,
                "document_discount_allocated_minor": row.get("document_discount_allocated_minor") or 0,
                "allocations": allocations,
            })
        return list(documents.values())

    def list_invoices(self, search="", status="همه", customer_party_id="", limit=None, offset=0):
        """List invoices with SQL-side search and optional bounded paging.

        ``limit=None`` preserves the historical full-list contract for internal
        reports. Register screens pass a page size to avoid loading every
        invoice and every line into memory just to paint the visible table.
        """
        clauses, args = [], []
        if status == "حذف‌شده":
            clauses.append("is_deleted=1")
        else:
            clauses.append("is_deleted=0")
            if status in ("پیش‌نویس", "تأییدشده", "لغوشده"):
                clauses.append("status=?")
                args.append(status)
        if customer_party_id:
            clauses.append("customer_party_id=?")
            args.append(str(customer_party_id))
        search_text = str(search or "").strip()
        if search_text:
            clauses.append("""(
                rasme_search_matches(?,document_no,customer_name_snapshot,warehouse_name_snapshot,notes,jalali_date,status)=1
                OR EXISTS (
                    SELECT 1 FROM sales_invoice_lines AS sil
                    WHERE sil.invoice_id=sales_invoices.id
                      AND rasme_search_matches(?,sil.product_name_snapshot,sil.product_code_snapshot,sil.cargo_mark)=1
                )
            )""")
            args.extend((search_text, search_text))
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        sql = "SELECT * FROM sales_invoices{} ORDER BY gregorian_date DESC,created_at DESC,document_no DESC".format(where)
        if limit is not None:
            safe_limit = max(1, min(int(limit), 5000))
            safe_offset = max(0, int(offset or 0))
            sql += " LIMIT ? OFFSET ?"
            args.extend((safe_limit, safe_offset))
        rows = self.database.connection.execute(sql, args).fetchall()
        items = [dict(row) for row in rows]
        for item in items:
            if str(item.get("inventory_sync_status") or "") in ("در انتظار ثبت", "در انتظار ثبت (نیازمند بررسی)"):
                sync_counts = self.database.connection.execute(
                    "SELECT COUNT(*) AS total, SUM(CASE WHEN status NOT IN ('ثبت‌شده','لغوشده با حذف فاکتور') "
                    "THEN 1 ELSE 0 END) AS pending FROM sales_outbox WHERE reference_id=?",
                    (str(item.get("id") or ""),),
                ).fetchone()
                total = int((sync_counts["total"] if sync_counts else 0) or 0)
                pending_count = int((sync_counts["pending"] if sync_counts else 0) or 0)
                if total and pending_count == 0:
                    with self.database.transaction() as conn:
                        conn.execute("UPDATE sales_invoices SET inventory_sync_status='ثبت‌شده' WHERE id=?",
                                     (str(item["id"]),))
                    item["inventory_sync_status"] = "ثبت‌شده"
                error_row = self.database.connection.execute(
                    "SELECT last_error FROM sales_outbox WHERE reference_id=? "
                    "AND status NOT IN ('ثبت‌شده','لغوشده با حذف فاکتور') AND COALESCE(last_error,'')<>'' "
                    "ORDER BY attempts DESC,created_at DESC LIMIT 1", (str(item.get("id") or ""),),
                ).fetchone()
                item["inventory_sync_error"] = str(error_row[0] or "") if error_row else ""
                if not total:
                    if not item["inventory_sync_error"]:
                        item["inventory_sync_error"] = "رویداد ثبت موجودی برای این فاکتور فروش پیدا نشد."
                    item["inventory_sync_status"] = "در انتظار ثبت (نیازمند بررسی)"
        return items

    def _proforma_payload(self, payload, actor_user_id="system"):
        header = self._snapshot_header(payload, actor_user_id=actor_user_id or "system")
        valid_until = _normalize_valid_until(payload.get("valid_until"), header["date_object"], required=True)
        lines, _calc = self._snapshot_lines(payload.get("lines") or (), warehouse_id=header["warehouse_id"])
        transport_costs, _freight = self._snapshot_transport_costs(payload)
        totals = self._totals(payload, lines)
        normalized = {"customer_party_id": header["customer_party_id"], "warehouse_id": header["warehouse_id"],
                      "jalali_date": header["jalali_date"], "gregorian_date": header["gregorian_date"],
                      "notes": header["notes"], "document_discount_minor": _amount(payload.get("document_discount_minor", 0), "تخفیف کل"),
                      "freight_minor": totals["freight_minor"],
                      "transport_costs": {item["leg_code"]: dict(item) for item in transport_costs},
                      "lines": lines, "valid_until": valid_until}
        return header, normalized, totals

    def create_proforma(self, payload, actor_user_id, reserved_document_no=None):
        header, normalized, totals = self._proforma_payload(payload, actor_user_id=actor_user_id)
        now = _now()
        party_code = header.get("party_custom_code", "")
        proforma_id = _id()
        with self.database.transaction() as conn:
            number = self._next_available_sales_proforma_number(
                conn, header["date_object"], reserved_document_no=reserved_document_no,
                party_code=party_code,
            )
            conn.execute("""INSERT INTO sales_proformas(
                id,document_no,jalali_date,gregorian_date,valid_until,customer_party_id,customer_name_snapshot,
                customer_identity_snapshot,warehouse_id,warehouse_name_snapshot,base_currency,status,gross_minor,
                line_discount_minor,document_discount_minor,freight_minor,vat_amount_minor,final_amount_minor,
                notes,payload_json,created_at,updated_at,created_by_user_id,updated_by_user_id
            ) VALUES(?,?,?,?,?,?,?,?,?,? ,?,'پیش‌نویس',?,?,?,?,?,?,?,?,?,?,?,?)""",
                (proforma_id, number, header["jalali_date"], header["gregorian_date"], normalized["valid_until"],
                 header["customer_party_id"], header["customer_name_snapshot"], header["customer_identity_snapshot"],
                 header["warehouse_id"], header["warehouse_name_snapshot"], header["base_currency"], totals["gross_minor"],
                 totals["line_discount_minor"], totals["document_discount_minor"], totals["freight_minor"],
                 totals["vat_amount_minor"], totals["final_amount_minor"], header["notes"],
                 json.dumps(normalized, ensure_ascii=False), now, now, str(actor_user_id), str(actor_user_id)))
            self._audit(conn, "پیش‌فاکتور فروش", proforma_id, actor_user_id, "ایجاد پیش‌نویس", {"document_no": number}, now)
        return self.get_proforma(proforma_id)

    def update_proforma_draft(self, proforma_id, payload, actor_user_id):
        header, normalized, totals = self._proforma_payload(payload, actor_user_id=actor_user_id)
        now = _now()
        with self.database.transaction() as conn:
            row = conn.execute("SELECT status,document_no FROM sales_proformas WHERE id=?", (str(proforma_id),)).fetchone()
            if not row or row["status"] != "پیش‌نویس":
                raise SalesValidationError("فقط پیش‌نویس پیش‌فاکتور فروش قابل ویرایش است.")
            previous_document_no = str(row["document_no"] or "")
            document_no = previous_document_no
            if not document_number_matches(
                    document_no, "sales_proforma", on_date=header["date_object"],
                    party_code=header.get("party_custom_code", "")):
                document_no = self._next_available_sales_proforma_number(
                    conn, header["date_object"], party_code=header.get("party_custom_code", ""),
                )
            conn.execute("""UPDATE sales_proformas SET document_no=?,jalali_date=?,gregorian_date=?,valid_until=?,customer_party_id=?,
                customer_name_snapshot=?,customer_identity_snapshot=?,warehouse_id=?,warehouse_name_snapshot=?,
                base_currency=?,gross_minor=?,line_discount_minor=?,document_discount_minor=?,freight_minor=?,
                vat_amount_minor=?,final_amount_minor=?,notes=?,payload_json=?,updated_at=?,updated_by_user_id=? WHERE id=?""",
                (document_no, header["jalali_date"], header["gregorian_date"], normalized["valid_until"], header["customer_party_id"],
                 header["customer_name_snapshot"], header["customer_identity_snapshot"], header["warehouse_id"],
                 header["warehouse_name_snapshot"], header["base_currency"], totals["gross_minor"],
                 totals["line_discount_minor"], totals["document_discount_minor"], totals["freight_minor"],
                 totals["vat_amount_minor"], totals["final_amount_minor"], header["notes"],
                 json.dumps(normalized, ensure_ascii=False), now, str(actor_user_id), str(proforma_id)))
            audit_details = {"line_count": len(normalized["lines"]), "document_no": document_no}
            if document_no != previous_document_no:
                audit_details["previous_document_no"] = previous_document_no
            self._audit(conn, "پیش‌فاکتور فروش", proforma_id, actor_user_id, "ویرایش پیش‌نویس", audit_details, now)
        return self.get_proforma(proforma_id)

    def get_proforma_for_edit(self, proforma_id):
        """Load a saved proforma for editing without recalculating stock allocations.

        Proformas do not reserve stock. Rebuilding FIFO/source allocation snapshots
        just to display the editor is expensive and is not required; save and convert
        paths perform the normal validation against current data.
        """
        row = self.database.connection.execute(
            "SELECT * FROM sales_proformas WHERE id=? AND is_deleted=0", (str(proforma_id),)
        ).fetchone()
        if not row:
            return None
        item = dict(row)
        payload = json.loads(item.get("payload_json") or "{}")
        item.update(payload)
        raw_lines = [dict(line or {}) for line in (payload.get("lines") or ())]
        if not raw_lines:
            return self.get_proforma(proforma_id)
        required_fields = ("product_id", "sale_unit_id", "base_unit_id", "sale_quantity",
                           "unit_price_minor", "tax_category", "vat_rate_snapshot")
        if any(not all(str(line.get(key) or "").strip() for key in required_fields) for line in raw_lines):
            # Historical/incomplete snapshots use the compatibility implementation.
            return self.get_proforma(proforma_id)
        totals = self._totals(payload, raw_lines)
        for line, calculated in zip(raw_lines, totals["lines"]):
            line.update({"gross_minor": calculated["gross_minor"],
                         "document_discount_allocated_minor": calculated["document_discount_allocated_minor"],
                         "net_tax_basis_minor": calculated["net_tax_basis_minor"],
                         "vat_amount_minor": calculated["vat_amount_minor"]})
        try:
            unit_map = {str(unit.get("id")): unit for unit in self.catalog_service.list_units(active_only=False)}
        except Exception:
            unit_map = {}
        for line in raw_lines:
            base_unit = unit_map.get(str(line.get("base_unit_id") or ""), {})
            line["base_unit_dimension_snapshot"] = str(base_unit.get("dimension") or line.get("base_unit_dimension_snapshot") or "")
        normalized_costs, _freight = self._snapshot_transport_costs(payload)
        item["lines"] = raw_lines
        item["transport_costs"] = normalized_costs
        return item

    def get_proforma(self, proforma_id):
        row = self.database.connection.execute("SELECT * FROM sales_proformas WHERE id=?", (str(proforma_id),)).fetchone()
        if not row:
            return None
        item = dict(row)
        payload = json.loads(item.pop("payload_json", "{}") or "{}")
        item.update(payload)
        normalized_lines, _calculation = self._snapshot_lines(
            list(payload.get("lines") or ()), allow_legacy_missing_weight=True,
            warehouse_id=item.get("warehouse_id"))
        totals = self._totals(payload, normalized_lines)
        for line, calculated in zip(normalized_lines, totals["lines"]):
            line.update({"gross_minor": calculated["gross_minor"],
                         "document_discount_allocated_minor": calculated["document_discount_allocated_minor"],
                         "net_tax_basis_minor": calculated["net_tax_basis_minor"],
                         "vat_amount_minor": calculated["vat_amount_minor"]})
            base_unit = self.catalog_service.get_unit(line.get("base_unit_id")) if line.get("base_unit_id") else None
            line["base_unit_dimension_snapshot"] = (base_unit or {}).get("dimension", "")
        normalized_costs, _freight = self._snapshot_transport_costs(payload)
        item["lines"] = normalized_lines
        item["transport_costs"] = normalized_costs
        return item

    @staticmethod
    def _proforma_register_filters(search="", status="همه"):
        clauses, args = [], []
        if status == "حذف‌شده":
            clauses.append("is_deleted=1")
        else:
            clauses.append("is_deleted=0")
            if status in ("پیش‌نویس", "صادرشده", "تبدیل‌شده", "لغوشده"):
                clauses.append("status=?")
                args.append(status)
        search_text = str(search or "").strip()
        if search_text:
            # Reuse the registered Persian-aware search function, but filter in SQL
            # before returning a page instead of fetching the complete register.
            clauses.append("rasme_search_matches(?,document_no,customer_name_snapshot,warehouse_name_snapshot,jalali_date,valid_until,status)=1")
            args.append(search_text)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        return where, args

    def count_proformas(self, search="", status="همه"):
        where, args = self._proforma_register_filters(search, status)
        row = self.database.connection.execute(
            "SELECT COUNT(*) FROM sales_proformas{}".format(where), args
        ).fetchone()
        return int(row[0] or 0)

    def list_proformas(self, search="", status="همه", limit=None, offset=0):
        where, args = self._proforma_register_filters(search, status)
        sql = "SELECT * FROM sales_proformas{} ORDER BY gregorian_date DESC,created_at DESC,document_no DESC".format(where)
        if limit is not None:
            try:
                page_size = max(1, min(1000, int(limit)))
                page_offset = max(0, int(offset or 0))
            except (TypeError, ValueError):
                raise ValueError("محدودهٔ صفحه‌بندی پیش‌فاکتورها معتبر نیست.")
            sql += " LIMIT ? OFFSET ?"
            args.extend((page_size, page_offset))
        return [dict(row) for row in self.database.connection.execute(sql, args).fetchall()]

    def issue_proforma(self, proforma_id, actor_user_id):
        now = _now()
        with self.database.transaction() as conn:
            row = conn.execute("SELECT status FROM sales_proformas WHERE id=?", (str(proforma_id),)).fetchone()
            if not row or row["status"] != "پیش‌نویس":
                raise SalesValidationError("فقط پیش‌نویس پیش‌فاکتور فروش قابل صدور است.")
            conn.execute("UPDATE sales_proformas SET status='صادرشده',issued_at=?,issued_by_user_id=?,updated_at=?,updated_by_user_id=? WHERE id=?",
                         (now, str(actor_user_id), now, str(actor_user_id), str(proforma_id)))
            self._audit(conn, "پیش‌فاکتور فروش", proforma_id, actor_user_id, "صدور", {}, now)
        return self.get_proforma(proforma_id)

    def cancel_proforma(self, proforma_id, actor_user_id, reason):
        reason = normalize_persian_display(reason or "").strip()
        if len(reason) < 5:
            raise SalesValidationError("علت لغو پیش‌فاکتور باید حداقل پنج نویسه باشد.")
        now = _now()
        with self.database.transaction() as conn:
            row = conn.execute("SELECT status FROM sales_proformas WHERE id=?", (str(proforma_id),)).fetchone()
            if not row or row["status"] not in ("پیش‌نویس", "صادرشده"):
                raise SalesValidationError("این پیش‌فاکتور قابل لغو نیست.")
            conn.execute("UPDATE sales_proformas SET status='لغوشده',cancelled_at=?,cancelled_by_user_id=?,cancellation_reason=?,updated_at=?,updated_by_user_id=? WHERE id=?",
                         (now, str(actor_user_id), reason, now, str(actor_user_id), str(proforma_id)))
            self._audit(conn, "پیش‌فاکتور فروش", proforma_id, actor_user_id, "لغو", {"reason": reason}, now)
        return self.get_proforma(proforma_id)

    def delete_proforma(self, proforma_id, actor_user_id):
        """Hide a draft/issued sales proforma while retaining its audit trail."""
        now = _now()
        with self.database.transaction() as conn:
            row = conn.execute("SELECT status,is_deleted,document_no FROM sales_proformas WHERE id=?", (str(proforma_id),)).fetchone()
            if not row or row["is_deleted"]:
                raise SalesValidationError("پیش‌فاکتور پیدا نشد یا قبلاً حذف شده است.")
            if row["status"] not in ("پیش‌نویس", "صادرشده"):
                raise SalesValidationError("پیش‌فاکتور تبدیل‌شده قابل حذف نیست؛ سابقه آن باید حفظ شود.")
            conn.execute("UPDATE sales_proformas SET is_deleted=1,deleted_at=?,deleted_by_user_id=?,updated_at=?,updated_by_user_id=? WHERE id=?",
                         (now, str(actor_user_id), now, str(actor_user_id), str(proforma_id)))
            self._audit(conn, "پیش‌فاکتور فروش", proforma_id, actor_user_id, "حذف", {"document_no": row["document_no"], "soft_delete": True}, now)
        return True

    def convert_proforma(self, proforma_id, actor_user_id):
        proforma = self.get_proforma(proforma_id)
        if not proforma or proforma.get("status") != "صادرشده" or proforma.get("converted_invoice_id"):
            raise SalesValidationError("فقط پیش‌فاکتور صادرشده و تبدیل‌نشده قابل تبدیل است.")
        payload = dict(proforma)
        payload["lines"] = proforma.get("lines") or []
        payload["transport_costs"] = {
            row.get("leg_code"): {key: row.get(key) for key in (
                "calculation_mode", "input_value", "calculation_basis", "actual_payer_type",
                "bearer_mode", "allocation_mode", "customer_share_percent", "shop_share_percent",
                "customer_share_amount", "shop_share_amount", "notes")}
            for row in proforma.get("transport_costs", ())
        }
        invoice = self.create_draft(payload, actor_user_id, source_proforma_id=proforma_id)
        return invoice

    def close(self):
        self.database.close()
