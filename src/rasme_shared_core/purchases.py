"""دفتر خرید قطعی و برگشت از خرید رسم کاسبی — مرحله نهم.

The purchase register is independent from consignment receipts. Confirmed owned
purchases enqueue idempotent stock events; immutable audit/outbox records make
cross-database synchronization recoverable without duplicating inventory.
"""
import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, date, timezone
from decimal import Decimal, InvalidOperation

from .persian_text import normalize_persian_display, search_matches, to_standard_digits, to_persian_digits, to_standard_decimal_text
from .purchase_workflow import calculate_purchase_invoice, calculate_purchase_return
from .numbering import (gregorian_to_jalali_parts, normalize_party_code, document_number_matches,
                       document_number_prefix, next_number_for_party, advance_sequence_for_party)
from rasme_kasebi_persian.core.jalali import jalali_to_gregorian
from .fiscal_lock import guard_document, guard_payload

SCHEMA_VERSION = 9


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
        raise PurchaseValidationError("مقدار «{}» معتبر نیست.".format(label))
    if not result.is_finite() or (positive and result <= 0) or (not positive and result < 0):
        raise PurchaseValidationError("مقدار «{}» معتبر نیست.".format(label))
    return result


def _decimal_text(value):
    value = value if isinstance(value, Decimal) else Decimal(str(value))
    return format(value.normalize(), "f") if value else "0"


def _amount(value, label="مبلغ"):
    raw = _digits(value)
    if not raw:
        return 0
    if not raw.isdigit():
        raise PurchaseValidationError("{} باید عدد صحیح و بدون علامت منفی باشد.".format(label))
    result = int(raw)
    if result > 9_000_000_000_000_000_000:
        raise PurchaseValidationError("{} بیش از حد مجاز است.".format(label))
    return result


def _gregorian_date(value):
    raw = str(value or "").strip()
    try:
        return date.fromisoformat(raw)
    except Exception:
        raise PurchaseValidationError("تاریخ میلادی پشتیبان معتبر نیست.")


def _normalize_valid_until(value, invoice_date, required=False):
    """Validate a Jalali proforma expiry and return canonical Persian digits."""
    raw = to_standard_digits(str(value or "")).replace("-", "/").replace(".", "/").strip()
    if not raw:
        if required:
            raise PurchaseValidationError("تاریخ اعتبار پیش‌فاکتور را از تقویم انتخاب کنید.")
        return ""
    parts = raw.split("/")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        raise PurchaseValidationError("تاریخ اعتبار باید به شکل سال/ماه/روز شمسی انتخاب شود.")
    try:
        year, month, day = (int(part) for part in parts)
        parsed = jalali_to_gregorian(year, month, day)
    except Exception:
        raise PurchaseValidationError("تاریخ اعتبار پیش‌فاکتور معتبر نیست.")
    if invoice_date and parsed < invoice_date:
        raise PurchaseValidationError("تاریخ اعتبار پیش‌فاکتور نمی‌تواند قبل از تاریخ صدور آن باشد.")
    return to_persian_digits("{:04d}/{:02d}/{:02d}".format(year, month, day))


class PurchaseValidationError(ValueError):
    """خطای قواعد ثبت خرید و برگشت از خرید."""


def allocate_shop_freight(lines, shop_freight_minor):
    """Allocate shop-borne purchase freight across lines without losing minor units."""
    freight = int(shop_freight_minor or 0)
    if freight < 0:
        raise PurchaseValidationError("هزینه حمل قابل سرمایه‌ای‌سازی نمی‌تواند منفی باشد.")
    rows = list(lines or ())
    allocations = [0 for _ in rows]
    if not freight:
        return allocations
    weights = [max(0, int(line["net_tax_basis_minor"] or 0)) for line in rows]
    total = sum(weights)
    if total <= 0:
        raise PurchaseValidationError("هزینه حمل سهم فروشگاه قابل سرشکن‌کردن نیست؛ بهای پایه ردیف‌های خرید را بررسی کنید.")
    fractions = []
    allocated = 0
    for idx, weight in enumerate(weights):
        raw_share = Decimal(freight) * Decimal(weight) / Decimal(total)
        floor_share = int(raw_share)
        allocations[idx] = floor_share
        allocated += floor_share
        fractions.append((raw_share - Decimal(floor_share), idx))
    remainder = freight - allocated
    for _fraction, idx in sorted(fractions, key=lambda pair: (-pair[0], pair[1]))[:remainder]:
        allocations[idx] += 1
    return allocations


class PurchaseDatabase(object):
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
                raise RuntimeError("ساختار دفتر خرید از نسخه برنامه جدیدتر است.")
            conn.execute("""CREATE TABLE IF NOT EXISTS purchase_schema_migrations(
                version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL, description TEXT NOT NULL)""")
            if current < 1:
                conn.execute("""CREATE TABLE purchase_invoices(
                    id TEXT PRIMARY KEY, document_no TEXT NOT NULL UNIQUE,
                    jalali_date TEXT NOT NULL, gregorian_date TEXT NOT NULL,
                    supplier_party_id TEXT NOT NULL, supplier_name_snapshot TEXT NOT NULL,
                    supplier_identity_snapshot TEXT NOT NULL DEFAULT '',
                    warehouse_id TEXT NOT NULL, warehouse_name_snapshot TEXT NOT NULL,
                    base_currency TEXT NOT NULL CHECK(base_currency IN ('IRR','IRT')),
                    status TEXT NOT NULL CHECK(status IN ('پیش‌نویس','تأییدشده','لغوشده')),
                    gross_minor INTEGER NOT NULL DEFAULT 0,
                    line_discount_minor INTEGER NOT NULL DEFAULT 0,
                    document_discount_minor INTEGER NOT NULL DEFAULT 0,
                    freight_minor INTEGER NOT NULL DEFAULT 0,
                    vat_amount_minor INTEGER NOT NULL DEFAULT 0,
                    input_vat_credit_minor INTEGER NOT NULL DEFAULT 0,
                    input_vat_noncredit_minor INTEGER NOT NULL DEFAULT 0,
                    final_amount_minor INTEGER NOT NULL DEFAULT 0,
                    notes TEXT NOT NULL DEFAULT '', inventory_sync_status TEXT NOT NULL DEFAULT 'بدون نیاز',
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    created_by_user_id TEXT NOT NULL, updated_by_user_id TEXT NOT NULL,
                    confirmed_at TEXT, confirmed_by_user_id TEXT,
                    cancelled_at TEXT, cancelled_by_user_id TEXT,
                    cancellation_reason TEXT NOT NULL DEFAULT ''
                )""")
                conn.execute("CREATE INDEX ix_purchase_invoices_date_status ON purchase_invoices(gregorian_date,status)")
                conn.execute("CREATE INDEX ix_purchase_invoices_supplier ON purchase_invoices(supplier_party_id,gregorian_date)")
                conn.execute("""CREATE TABLE purchase_invoice_lines(
                    id TEXT PRIMARY KEY, invoice_id TEXT NOT NULL, line_no INTEGER NOT NULL,
                    product_id TEXT NOT NULL, product_code_snapshot TEXT NOT NULL DEFAULT '',
                    product_name_snapshot TEXT NOT NULL,
                    purchase_unit_id TEXT NOT NULL, purchase_unit_name_snapshot TEXT NOT NULL,
                    conversion_mode TEXT NOT NULL CHECK(conversion_mode IN ('ثابت','متغیر')),
                    factor_to_base_snapshot TEXT, purchase_quantity TEXT NOT NULL,
                    base_unit_id TEXT NOT NULL, base_unit_name_snapshot TEXT NOT NULL,
                    base_quantity TEXT NOT NULL, unit_price_minor INTEGER NOT NULL,
                    gross_minor INTEGER NOT NULL, line_discount_minor INTEGER NOT NULL,
                    document_discount_allocated_minor INTEGER NOT NULL DEFAULT 0,
                    net_tax_basis_minor INTEGER NOT NULL DEFAULT 0, tax_category TEXT NOT NULL,
                    vat_rate_snapshot TEXT NOT NULL DEFAULT '0', vat_amount_minor INTEGER NOT NULL DEFAULT 0,
                    input_credit_eligible INTEGER NOT NULL DEFAULT 1,
                    inventory_source_id TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '', UNIQUE(invoice_id,line_no),
                    FOREIGN KEY(invoice_id) REFERENCES purchase_invoices(id) ON DELETE RESTRICT
                )""")
                conn.execute("CREATE INDEX ix_purchase_lines_product ON purchase_invoice_lines(product_id)")
                conn.execute("""CREATE TABLE purchase_transport_costs(
                    id TEXT PRIMARY KEY, invoice_id TEXT NOT NULL,
                    leg_code TEXT NOT NULL CHECK(leg_code IN ('to_depot','depot_to_warehouse')),
                    calculation_mode TEXT NOT NULL CHECK(calculation_mode IN ('مبلغ ثابت','درصد')),
                    input_value TEXT NOT NULL, calculation_basis INTEGER NOT NULL DEFAULT 0,
                    total_amount INTEGER NOT NULL CHECK(total_amount >= 0),
                    actual_payer_type TEXT NOT NULL CHECK(actual_payer_type IN ('فروشگاه','تأمین‌کننده')),
                    bearer_mode TEXT NOT NULL CHECK(bearer_mode IN ('فروشگاه','تأمین‌کننده','مشترک')),
                    allocation_mode TEXT NOT NULL CHECK(allocation_mode IN ('درصد','مبلغ ثابت')),
                    supplier_share_percent TEXT NOT NULL DEFAULT '0',
                    shop_share_percent TEXT NOT NULL DEFAULT '0',
                    supplier_share_amount INTEGER NOT NULL DEFAULT 0 CHECK(supplier_share_amount >= 0),
                    shop_share_amount INTEGER NOT NULL DEFAULT 0 CHECK(shop_share_amount >= 0),
                    notes TEXT NOT NULL DEFAULT '', UNIQUE(invoice_id,leg_code),
                    FOREIGN KEY(invoice_id) REFERENCES purchase_invoices(id) ON DELETE RESTRICT
                )""")
                conn.execute("CREATE INDEX ix_purchase_transport_invoice ON purchase_transport_costs(invoice_id)")
                conn.execute("""CREATE TRIGGER trg_purchase_transport_insert_draft_only
                    BEFORE INSERT ON purchase_transport_costs
                    WHEN (SELECT status FROM purchase_invoices WHERE id=NEW.invoice_id) <> 'پیش‌نویس'
                    BEGIN SELECT RAISE(ABORT,'purchase transport costs can be added only to drafts'); END""")
                conn.execute("""CREATE TRIGGER trg_purchase_transport_delete_draft_only
                    BEFORE DELETE ON purchase_transport_costs
                    WHEN (SELECT status FROM purchase_invoices WHERE id=OLD.invoice_id) <> 'پیش‌نویس'
                    BEGIN SELECT RAISE(ABORT,'confirmed purchase transport costs are immutable'); END""")
                conn.execute("""CREATE TRIGGER trg_purchase_transport_update_draft_only
                    BEFORE UPDATE ON purchase_transport_costs
                    WHEN (SELECT status FROM purchase_invoices WHERE id=OLD.invoice_id) <> 'پیش‌نویس'
                    BEGIN SELECT RAISE(ABORT,'confirmed purchase transport costs are immutable'); END""")
                conn.execute("""CREATE TABLE purchase_returns(
                    id TEXT PRIMARY KEY, document_no TEXT NOT NULL UNIQUE,
                    jalali_date TEXT NOT NULL, gregorian_date TEXT NOT NULL,
                    purchase_invoice_id TEXT NOT NULL, purchase_document_no_snapshot TEXT NOT NULL,
                    supplier_party_id TEXT NOT NULL, supplier_name_snapshot TEXT NOT NULL,
                    warehouse_id TEXT NOT NULL, warehouse_name_snapshot TEXT NOT NULL,
                    base_currency TEXT NOT NULL CHECK(base_currency IN ('IRR','IRT')),
                    status TEXT NOT NULL CHECK(status IN ('تأییدشده','لغوشده')),
                    net_credit_minor INTEGER NOT NULL DEFAULT 0,
                    vat_credit_minor INTEGER NOT NULL DEFAULT 0,
                    supplier_credit_minor INTEGER NOT NULL DEFAULT 0,
                    reason TEXT NOT NULL, inventory_sync_status TEXT NOT NULL DEFAULT 'در انتظار ثبت',
                    created_at TEXT NOT NULL, created_by_user_id TEXT NOT NULL,
                    FOREIGN KEY(purchase_invoice_id) REFERENCES purchase_invoices(id) ON DELETE RESTRICT
                )""")
                conn.execute("CREATE INDEX ix_purchase_returns_invoice ON purchase_returns(purchase_invoice_id)")
                conn.execute("""CREATE TABLE purchase_return_lines(
                    id TEXT PRIMARY KEY, return_id TEXT NOT NULL, purchase_line_id TEXT NOT NULL,
                    product_id TEXT NOT NULL, product_name_snapshot TEXT NOT NULL,
                    returned_quantity TEXT NOT NULL, purchase_unit_name_snapshot TEXT NOT NULL,
                    base_quantity TEXT NOT NULL, base_unit_name_snapshot TEXT NOT NULL,
                    net_credit_minor INTEGER NOT NULL,
                    vat_credit_minor INTEGER NOT NULL, supplier_credit_minor INTEGER NOT NULL,
                    input_credit_reversal_minor INTEGER NOT NULL,
                    FOREIGN KEY(return_id) REFERENCES purchase_returns(id) ON DELETE RESTRICT,
                    FOREIGN KEY(purchase_line_id) REFERENCES purchase_invoice_lines(id) ON DELETE RESTRICT
                )""")
                conn.execute("""CREATE TABLE purchase_outbox(
                    id TEXT PRIMARY KEY, event_type TEXT NOT NULL CHECK(event_type IN ('ورود خرید','برگشت خرید')),
                    reference_id TEXT NOT NULL, reference_line_id TEXT NOT NULL,
                    payload_json TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'در انتظار',
                    attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL, processed_at TEXT
                )""")
                conn.execute("CREATE INDEX ix_purchase_outbox_status ON purchase_outbox(status,created_at)")
                conn.execute("""CREATE TABLE purchase_audit(
                    id TEXT PRIMARY KEY, document_type TEXT NOT NULL, document_id TEXT NOT NULL,
                    occurred_at TEXT NOT NULL, actor_user_id TEXT NOT NULL,
                    event_type TEXT NOT NULL, details_json TEXT NOT NULL DEFAULT '{}'
                )""")
                conn.execute("CREATE INDEX ix_purchase_audit_doc ON purchase_audit(document_type,document_id,occurred_at)")
                for table in ("purchase_audit", "purchase_outbox", "purchase_return_lines", "purchase_returns", "purchase_invoices"):
                    conn.execute("""CREATE TRIGGER trg_{}_no_delete BEFORE DELETE ON {} BEGIN
                        SELECT RAISE(ABORT,'purchase records cannot be physically deleted'); END""".format(table, table))
                conn.execute("""CREATE TRIGGER trg_purchase_return_lines_no_update
                    BEFORE UPDATE ON purchase_return_lines BEGIN
                        SELECT RAISE(ABORT,'confirmed purchase return lines are immutable'); END""")
                conn.execute("""CREATE TRIGGER trg_purchase_returns_immutable_snapshot
                    BEFORE UPDATE ON purchase_returns
                    WHEN NEW.id IS NOT OLD.id OR NEW.document_no IS NOT OLD.document_no
                      OR NEW.purchase_invoice_id IS NOT OLD.purchase_invoice_id
                      OR NEW.purchase_document_no_snapshot IS NOT OLD.purchase_document_no_snapshot
                      OR NEW.supplier_party_id IS NOT OLD.supplier_party_id
                      OR NEW.supplier_name_snapshot IS NOT OLD.supplier_name_snapshot
                      OR NEW.warehouse_id IS NOT OLD.warehouse_id
                      OR NEW.warehouse_name_snapshot IS NOT OLD.warehouse_name_snapshot
                      OR NEW.base_currency IS NOT OLD.base_currency OR NEW.status IS NOT OLD.status
                      OR NEW.net_credit_minor IS NOT OLD.net_credit_minor
                      OR NEW.vat_credit_minor IS NOT OLD.vat_credit_minor
                      OR NEW.supplier_credit_minor IS NOT OLD.supplier_credit_minor
                      OR NEW.reason IS NOT OLD.reason OR NEW.created_at IS NOT OLD.created_at
                      OR NEW.created_by_user_id IS NOT OLD.created_by_user_id
                    BEGIN SELECT RAISE(ABORT,'confirmed purchase return snapshot is immutable'); END""")
                conn.execute("""CREATE TRIGGER trg_purchase_invoice_lines_insert_draft_only
                    BEFORE INSERT ON purchase_invoice_lines
                    WHEN (SELECT status FROM purchase_invoices WHERE id=NEW.invoice_id) <> 'پیش‌نویس'
                    BEGIN SELECT RAISE(ABORT,'purchase lines can be added only to drafts'); END""")
                conn.execute("""CREATE TRIGGER trg_purchase_invoice_lines_delete_confirmed
                    BEFORE DELETE ON purchase_invoice_lines
                    WHEN EXISTS(SELECT 1 FROM purchase_invoices i WHERE i.id=OLD.invoice_id AND i.status<>'پیش‌نویس')
                    BEGIN SELECT RAISE(ABORT,'confirmed purchase lines are immutable'); END""")
                conn.execute("""CREATE TRIGGER trg_purchase_invoice_lines_update_confirmed
                    BEFORE UPDATE ON purchase_invoice_lines
                    WHEN EXISTS(SELECT 1 FROM purchase_invoices i WHERE i.id=OLD.invoice_id AND i.status<>'پیش‌نویس')
                    AND (NEW.id IS NOT OLD.id OR NEW.invoice_id IS NOT OLD.invoice_id OR NEW.line_no IS NOT OLD.line_no
                      OR NEW.product_id IS NOT OLD.product_id OR NEW.product_code_snapshot IS NOT OLD.product_code_snapshot
                      OR NEW.product_name_snapshot IS NOT OLD.product_name_snapshot OR NEW.purchase_unit_id IS NOT OLD.purchase_unit_id
                      OR NEW.purchase_unit_name_snapshot IS NOT OLD.purchase_unit_name_snapshot OR NEW.conversion_mode IS NOT OLD.conversion_mode
                      OR NEW.factor_to_base_snapshot IS NOT OLD.factor_to_base_snapshot OR NEW.purchase_quantity IS NOT OLD.purchase_quantity
                      OR NEW.base_unit_id IS NOT OLD.base_unit_id OR NEW.base_unit_name_snapshot IS NOT OLD.base_unit_name_snapshot
                      OR NEW.base_quantity IS NOT OLD.base_quantity OR NEW.unit_price_minor IS NOT OLD.unit_price_minor
                      OR NEW.gross_minor IS NOT OLD.gross_minor OR NEW.line_discount_minor IS NOT OLD.line_discount_minor
                      OR NEW.document_discount_allocated_minor IS NOT OLD.document_discount_allocated_minor
                      OR NEW.net_tax_basis_minor IS NOT OLD.net_tax_basis_minor OR NEW.tax_category IS NOT OLD.tax_category
                      OR NEW.vat_rate_snapshot IS NOT OLD.vat_rate_snapshot OR NEW.vat_amount_minor IS NOT OLD.vat_amount_minor
                      OR NEW.input_credit_eligible IS NOT OLD.input_credit_eligible OR NEW.notes IS NOT OLD.notes
                      OR (OLD.inventory_source_id<>'' AND NEW.inventory_source_id IS NOT OLD.inventory_source_id))
                    BEGIN SELECT RAISE(ABORT,'confirmed purchase lines are immutable'); END""")
                conn.execute("""CREATE TRIGGER trg_purchase_invoice_header_update_confirmed
                    BEFORE UPDATE ON purchase_invoices
                    WHEN OLD.status<>'پیش‌نویس' AND (
                      NEW.id IS NOT OLD.id OR NEW.document_no IS NOT OLD.document_no OR NEW.jalali_date IS NOT OLD.jalali_date
                      OR NEW.gregorian_date IS NOT OLD.gregorian_date OR NEW.supplier_party_id IS NOT OLD.supplier_party_id
                      OR NEW.supplier_name_snapshot IS NOT OLD.supplier_name_snapshot OR NEW.supplier_identity_snapshot IS NOT OLD.supplier_identity_snapshot
                      OR NEW.warehouse_id IS NOT OLD.warehouse_id OR NEW.warehouse_name_snapshot IS NOT OLD.warehouse_name_snapshot
                      OR NEW.base_currency IS NOT OLD.base_currency OR NEW.status IS NOT OLD.status
                      OR NEW.gross_minor IS NOT OLD.gross_minor OR NEW.line_discount_minor IS NOT OLD.line_discount_minor
                      OR NEW.document_discount_minor IS NOT OLD.document_discount_minor OR NEW.freight_minor IS NOT OLD.freight_minor
                      OR NEW.vat_amount_minor IS NOT OLD.vat_amount_minor OR NEW.input_vat_credit_minor IS NOT OLD.input_vat_credit_minor
                      OR NEW.input_vat_noncredit_minor IS NOT OLD.input_vat_noncredit_minor OR NEW.final_amount_minor IS NOT OLD.final_amount_minor
                      OR NEW.notes IS NOT OLD.notes OR NEW.created_at IS NOT OLD.created_at OR NEW.created_by_user_id IS NOT OLD.created_by_user_id
                      OR NEW.confirmed_at IS NOT OLD.confirmed_at OR NEW.confirmed_by_user_id IS NOT OLD.confirmed_by_user_id
                      OR NEW.cancelled_at IS NOT OLD.cancelled_at OR NEW.cancelled_by_user_id IS NOT OLD.cancelled_by_user_id
                      OR NEW.cancellation_reason IS NOT OLD.cancellation_reason)
                    BEGIN SELECT RAISE(ABORT,'confirmed purchase invoice is immutable'); END""")
                conn.execute("""CREATE TRIGGER trg_purchase_audit_no_update BEFORE UPDATE ON purchase_audit BEGIN
                    SELECT RAISE(ABORT,'purchase audit is immutable'); END""")
                conn.execute("INSERT INTO purchase_schema_migrations(version,applied_at,description) VALUES(1,?,?)",
                             (now_text, "دفتر فاکتور خرید، برگشت خرید، ردیف‌ها، رویدادهای موجودی و ممیزی تغییرناپذیر"))
                conn.execute("PRAGMA user_version=1")
                current = 1
            if current < 2:
                columns = {row[1] for row in conn.execute("PRAGMA table_info(purchase_invoices)").fetchall()}
                if "source_proforma_id" not in columns:
                    conn.execute("ALTER TABLE purchase_invoices ADD COLUMN source_proforma_id TEXT NOT NULL DEFAULT ''")
                conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_purchase_invoice_source_proforma "
                             "ON purchase_invoices(source_proforma_id) WHERE source_proforma_id<>''")
                conn.execute("""CREATE TABLE IF NOT EXISTS purchase_proformas(
                    id TEXT PRIMARY KEY, document_no TEXT NOT NULL UNIQUE,
                    jalali_date TEXT NOT NULL, gregorian_date TEXT NOT NULL,
                    supplier_party_id TEXT NOT NULL, supplier_name_snapshot TEXT NOT NULL,
                    supplier_identity_snapshot TEXT NOT NULL DEFAULT '',
                    warehouse_id TEXT NOT NULL, warehouse_name_snapshot TEXT NOT NULL,
                    base_currency TEXT NOT NULL CHECK(base_currency IN ('IRR','IRT')),
                    status TEXT NOT NULL CHECK(status IN ('پیش‌نویس','صادرشده','تبدیل‌شده','لغوشده')),
                    gross_minor INTEGER NOT NULL DEFAULT 0,
                    line_discount_minor INTEGER NOT NULL DEFAULT 0,
                    document_discount_minor INTEGER NOT NULL DEFAULT 0,
                    freight_minor INTEGER NOT NULL DEFAULT 0,
                    vat_amount_minor INTEGER NOT NULL DEFAULT 0,
                    final_amount_minor INTEGER NOT NULL DEFAULT 0,
                    valid_until TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '',
                    payload_json TEXT NOT NULL,
                    converted_invoice_id TEXT NOT NULL DEFAULT '',
                    cancellation_reason TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    created_by_user_id TEXT NOT NULL, updated_by_user_id TEXT NOT NULL
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_purchase_proformas_date_status "
                             "ON purchase_proformas(gregorian_date,status)")
                conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_purchase_proformas_no_delete
                    BEFORE DELETE ON purchase_proformas BEGIN
                        SELECT RAISE(ABORT,'purchase proformas cannot be physically deleted');
                    END""")
                conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_purchase_proformas_snapshot_immutable
                    BEFORE UPDATE ON purchase_proformas
                    WHEN OLD.status IN ('صادرشده','تبدیل‌شده','لغوشده') AND (
                      NEW.id IS NOT OLD.id OR NEW.document_no IS NOT OLD.document_no
                      OR NEW.jalali_date IS NOT OLD.jalali_date OR NEW.gregorian_date IS NOT OLD.gregorian_date
                      OR NEW.supplier_party_id IS NOT OLD.supplier_party_id
                      OR NEW.supplier_name_snapshot IS NOT OLD.supplier_name_snapshot
                      OR NEW.warehouse_id IS NOT OLD.warehouse_id
                      OR NEW.warehouse_name_snapshot IS NOT OLD.warehouse_name_snapshot
                      OR NEW.base_currency IS NOT OLD.base_currency OR NEW.gross_minor IS NOT OLD.gross_minor
                      OR NEW.line_discount_minor IS NOT OLD.line_discount_minor
                      OR NEW.document_discount_minor IS NOT OLD.document_discount_minor
                      OR NEW.freight_minor IS NOT OLD.freight_minor OR NEW.vat_amount_minor IS NOT OLD.vat_amount_minor
                      OR NEW.final_amount_minor IS NOT OLD.final_amount_minor OR NEW.payload_json IS NOT OLD.payload_json
                      OR NEW.created_at IS NOT OLD.created_at OR NEW.created_by_user_id IS NOT OLD.created_by_user_id
                    ) BEGIN SELECT RAISE(ABORT,'issued purchase proforma snapshot is immutable'); END""")
                conn.execute("INSERT OR IGNORE INTO purchase_schema_migrations(version,applied_at,description) VALUES(2,?,?)",
                             (now_text, "افزودن پیش‌فاکتور خرید مستقل و اتصال امن آن به فاکتور قطعی"))
                conn.execute("PRAGMA user_version=2")
                current = 2
            if current < 3:
                line_columns = {row[1] for row in conn.execute("PRAGMA table_info(purchase_invoice_lines)").fetchall()}
                for name, definition in (
                    ("purchase_weight_value_snapshot", "TEXT NOT NULL DEFAULT ''"),
                    ("purchase_weight_unit_id", "TEXT NOT NULL DEFAULT ''"),
                    ("purchase_weight_unit_name_snapshot", "TEXT NOT NULL DEFAULT ''"),
                ):
                    if name not in line_columns:
                        conn.execute("ALTER TABLE purchase_invoice_lines ADD COLUMN {} {}".format(name, definition))
                return_columns = {row[1] for row in conn.execute("PRAGMA table_info(purchase_return_lines)").fetchall()}
                for name, definition in (
                    ("returned_weight_value_snapshot", "TEXT NOT NULL DEFAULT ''"),
                    ("weight_unit_name_snapshot", "TEXT NOT NULL DEFAULT ''"),
                ):
                    if name not in return_columns:
                        conn.execute("ALTER TABLE purchase_return_lines ADD COLUMN {} {}".format(name, definition))
                conn.execute("DROP TRIGGER IF EXISTS trg_purchase_invoice_lines_update_confirmed")
                conn.execute("""CREATE TRIGGER trg_purchase_invoice_lines_update_confirmed
                    BEFORE UPDATE ON purchase_invoice_lines
                    WHEN EXISTS(SELECT 1 FROM purchase_invoices i WHERE i.id=OLD.invoice_id AND i.status<>'پیش‌نویس')
                    AND (NEW.id IS NOT OLD.id OR NEW.invoice_id IS NOT OLD.invoice_id OR NEW.line_no IS NOT OLD.line_no
                      OR NEW.product_id IS NOT OLD.product_id OR NEW.product_code_snapshot IS NOT OLD.product_code_snapshot
                      OR NEW.product_name_snapshot IS NOT OLD.product_name_snapshot OR NEW.purchase_unit_id IS NOT OLD.purchase_unit_id
                      OR NEW.purchase_unit_name_snapshot IS NOT OLD.purchase_unit_name_snapshot OR NEW.conversion_mode IS NOT OLD.conversion_mode
                      OR NEW.factor_to_base_snapshot IS NOT OLD.factor_to_base_snapshot OR NEW.purchase_quantity IS NOT OLD.purchase_quantity
                      OR NEW.base_unit_id IS NOT OLD.base_unit_id OR NEW.base_unit_name_snapshot IS NOT OLD.base_unit_name_snapshot
                      OR NEW.base_quantity IS NOT OLD.base_quantity OR NEW.purchase_weight_value_snapshot IS NOT OLD.purchase_weight_value_snapshot
                      OR NEW.purchase_weight_unit_id IS NOT OLD.purchase_weight_unit_id
                      OR NEW.purchase_weight_unit_name_snapshot IS NOT OLD.purchase_weight_unit_name_snapshot
                      OR NEW.unit_price_minor IS NOT OLD.unit_price_minor OR NEW.gross_minor IS NOT OLD.gross_minor
                      OR NEW.line_discount_minor IS NOT OLD.line_discount_minor
                      OR NEW.document_discount_allocated_minor IS NOT OLD.document_discount_allocated_minor
                      OR NEW.net_tax_basis_minor IS NOT OLD.net_tax_basis_minor OR NEW.tax_category IS NOT OLD.tax_category
                      OR NEW.vat_rate_snapshot IS NOT OLD.vat_rate_snapshot OR NEW.vat_amount_minor IS NOT OLD.vat_amount_minor
                      OR NEW.input_credit_eligible IS NOT OLD.input_credit_eligible OR NEW.notes IS NOT OLD.notes
                      OR (OLD.inventory_source_id<>'' AND NEW.inventory_source_id IS NOT OLD.inventory_source_id))
                    BEGIN SELECT RAISE(ABORT,'confirmed purchase lines are immutable'); END""")
                conn.execute("INSERT OR IGNORE INTO purchase_schema_migrations(version,applied_at,description) VALUES(3,?,?)",
                             (now_text, "ثبت واحد و مقدار وزن خریداری‌شده به‌صورت مستقل از مقدار پایه انبار"))
                conn.execute("PRAGMA user_version=3")
                current = 3
            if current < 4:
                line_columns = {row[1] for row in conn.execute("PRAGMA table_info(purchase_invoice_lines)").fetchall()}
                if "price_basis_mode" not in line_columns:
                    # Historical invoices used the package-count price basis.
                    # The DEFAULT preserves their saved totals and their
                    # printed unit-price meaning; new invoices explicitly save
                    # the independent weight basis.
                    conn.execute("ALTER TABLE purchase_invoice_lines ADD COLUMN price_basis_mode TEXT NOT NULL DEFAULT 'بسته‌بندی'")
                conn.execute("DROP TRIGGER IF EXISTS trg_purchase_invoice_lines_update_confirmed")
                conn.execute("""CREATE TRIGGER trg_purchase_invoice_lines_update_confirmed
                    BEFORE UPDATE ON purchase_invoice_lines
                    WHEN EXISTS(SELECT 1 FROM purchase_invoices i WHERE i.id=OLD.invoice_id AND i.status<>'پیش‌نویس')
                    AND (NEW.id IS NOT OLD.id OR NEW.invoice_id IS NOT OLD.invoice_id OR NEW.line_no IS NOT OLD.line_no
                      OR NEW.product_id IS NOT OLD.product_id OR NEW.product_code_snapshot IS NOT OLD.product_code_snapshot
                      OR NEW.product_name_snapshot IS NOT OLD.product_name_snapshot OR NEW.purchase_unit_id IS NOT OLD.purchase_unit_id
                      OR NEW.purchase_unit_name_snapshot IS NOT OLD.purchase_unit_name_snapshot OR NEW.conversion_mode IS NOT OLD.conversion_mode
                      OR NEW.factor_to_base_snapshot IS NOT OLD.factor_to_base_snapshot OR NEW.purchase_quantity IS NOT OLD.purchase_quantity
                      OR NEW.base_unit_id IS NOT OLD.base_unit_id OR NEW.base_unit_name_snapshot IS NOT OLD.base_unit_name_snapshot
                      OR NEW.base_quantity IS NOT OLD.base_quantity OR NEW.purchase_weight_value_snapshot IS NOT OLD.purchase_weight_value_snapshot
                      OR NEW.purchase_weight_unit_id IS NOT OLD.purchase_weight_unit_id
                      OR NEW.purchase_weight_unit_name_snapshot IS NOT OLD.purchase_weight_unit_name_snapshot
                      OR NEW.price_basis_mode IS NOT OLD.price_basis_mode
                      OR NEW.unit_price_minor IS NOT OLD.unit_price_minor OR NEW.gross_minor IS NOT OLD.gross_minor
                      OR NEW.line_discount_minor IS NOT OLD.line_discount_minor
                      OR NEW.document_discount_allocated_minor IS NOT OLD.document_discount_allocated_minor
                      OR NEW.net_tax_basis_minor IS NOT OLD.net_tax_basis_minor OR NEW.tax_category IS NOT OLD.tax_category
                      OR NEW.vat_rate_snapshot IS NOT OLD.vat_rate_snapshot OR NEW.vat_amount_minor IS NOT OLD.vat_amount_minor
                      OR NEW.input_credit_eligible IS NOT OLD.input_credit_eligible OR NEW.notes IS NOT OLD.notes
                      OR (OLD.inventory_source_id<>'' AND NEW.inventory_source_id IS NOT OLD.inventory_source_id))
                    BEGIN SELECT RAISE(ABORT,'confirmed purchase lines are immutable'); END""")
                conn.execute("INSERT OR IGNORE INTO purchase_schema_migrations(version,applied_at,description) VALUES(4,?,?)",
                             (now_text, "ثبت نوع مبنای قیمت هر ردیف و حفظ سازگاری قیمت‌های بسته‌بندی اسناد قدیمی"))
                conn.execute("PRAGMA user_version=4")
                current = 4
            if current < 5:
                line_columns = {row[1] for row in conn.execute("PRAGMA table_info(purchase_invoice_lines)").fetchall()}
                if "cargo_mark" not in line_columns:
                    conn.execute("ALTER TABLE purchase_invoice_lines ADD COLUMN cargo_mark TEXT NOT NULL DEFAULT ''")
                # Cargo marks are part of the immutable line snapshot once a
                # purchase is confirmed, just like product, quantity and price.
                conn.execute("DROP TRIGGER IF EXISTS trg_purchase_invoice_lines_update_confirmed")
                conn.execute("""CREATE TRIGGER trg_purchase_invoice_lines_update_confirmed
                    BEFORE UPDATE ON purchase_invoice_lines
                    WHEN EXISTS(SELECT 1 FROM purchase_invoices i WHERE i.id=OLD.invoice_id AND i.status<>'پیش‌نویس')
                    AND (NEW.id IS NOT OLD.id OR NEW.invoice_id IS NOT OLD.invoice_id OR NEW.line_no IS NOT OLD.line_no
                      OR NEW.product_id IS NOT OLD.product_id OR NEW.product_code_snapshot IS NOT OLD.product_code_snapshot
                      OR NEW.product_name_snapshot IS NOT OLD.product_name_snapshot OR NEW.purchase_unit_id IS NOT OLD.purchase_unit_id
                      OR NEW.purchase_unit_name_snapshot IS NOT OLD.purchase_unit_name_snapshot OR NEW.conversion_mode IS NOT OLD.conversion_mode
                      OR NEW.factor_to_base_snapshot IS NOT OLD.factor_to_base_snapshot OR NEW.purchase_quantity IS NOT OLD.purchase_quantity
                      OR NEW.base_unit_id IS NOT OLD.base_unit_id OR NEW.base_unit_name_snapshot IS NOT OLD.base_unit_name_snapshot
                      OR NEW.base_quantity IS NOT OLD.base_quantity OR NEW.purchase_weight_value_snapshot IS NOT OLD.purchase_weight_value_snapshot
                      OR NEW.purchase_weight_unit_id IS NOT OLD.purchase_weight_unit_id
                      OR NEW.purchase_weight_unit_name_snapshot IS NOT OLD.purchase_weight_unit_name_snapshot
                      OR NEW.price_basis_mode IS NOT OLD.price_basis_mode OR NEW.cargo_mark IS NOT OLD.cargo_mark
                      OR NEW.unit_price_minor IS NOT OLD.unit_price_minor OR NEW.gross_minor IS NOT OLD.gross_minor
                      OR NEW.line_discount_minor IS NOT OLD.line_discount_minor
                      OR NEW.document_discount_allocated_minor IS NOT OLD.document_discount_allocated_minor
                      OR NEW.net_tax_basis_minor IS NOT OLD.net_tax_basis_minor OR NEW.tax_category IS NOT OLD.tax_category
                      OR NEW.vat_rate_snapshot IS NOT OLD.vat_rate_snapshot OR NEW.vat_amount_minor IS NOT OLD.vat_amount_minor
                      OR NEW.input_credit_eligible IS NOT OLD.input_credit_eligible OR NEW.notes IS NOT OLD.notes
                      OR (OLD.inventory_source_id<>'' AND NEW.inventory_source_id IS NOT OLD.inventory_source_id))
                    BEGIN SELECT RAISE(ABORT,'confirmed purchase lines are immutable'); END""")
                conn.execute("INSERT OR IGNORE INTO purchase_schema_migrations(version,applied_at,description) VALUES(5,?,?)",
                             (now_text, "افزودن علامت بار مستقل به ردیف فاکتور خرید و حفظ آن در موجودی"))
                conn.execute("PRAGMA user_version=5")
                current = 5
            if current < 6:
                for table in ("purchase_invoices", "purchase_proformas"):
                    columns = {row[1] for row in conn.execute("PRAGMA table_info({})".format(table)).fetchall()}
                    if "is_deleted" not in columns:
                        conn.execute("ALTER TABLE {} ADD COLUMN is_deleted INTEGER NOT NULL DEFAULT 0".format(table))
                    if "deleted_at" not in columns:
                        conn.execute("ALTER TABLE {} ADD COLUMN deleted_at TEXT".format(table))
                    if "deleted_by_user_id" not in columns:
                        conn.execute("ALTER TABLE {} ADD COLUMN deleted_by_user_id TEXT NOT NULL DEFAULT ''".format(table))
                conn.execute("CREATE INDEX IF NOT EXISTS ix_purchase_invoice_deleted ON purchase_invoices(is_deleted,status)")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_purchase_proforma_deleted ON purchase_proformas(is_deleted,status)")
                conn.execute("INSERT OR IGNORE INTO purchase_schema_migrations(version,applied_at,description) VALUES(6,?,?)",
                             (now_text, "افزودن حذف نرم و قابل‌ردیابی پیش‌نویس‌ها و پیش‌فاکتورهای خرید"))
                conn.execute("PRAGMA user_version=6")
                current = 6
            if current < 7:
                conn.execute("""CREATE TABLE IF NOT EXISTS purchase_revision_guard(
                    invoice_id TEXT PRIMARY KEY, revision_id TEXT NOT NULL, actor_user_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(invoice_id) REFERENCES purchase_invoices(id) ON DELETE RESTRICT
                )""")
                conn.execute("DROP TRIGGER IF EXISTS trg_purchase_invoice_header_update_confirmed")
                conn.execute("""CREATE TRIGGER trg_purchase_invoice_header_update_confirmed
                    BEFORE UPDATE ON purchase_invoices
                    WHEN OLD.status<>'پیش‌نویس'
                     AND NOT EXISTS(SELECT 1 FROM purchase_revision_guard g WHERE g.invoice_id=OLD.id)
                     AND (
                      NEW.id IS NOT OLD.id OR NEW.document_no IS NOT OLD.document_no OR NEW.jalali_date IS NOT OLD.jalali_date
                      OR NEW.gregorian_date IS NOT OLD.gregorian_date OR NEW.supplier_party_id IS NOT OLD.supplier_party_id
                      OR NEW.supplier_name_snapshot IS NOT OLD.supplier_name_snapshot OR NEW.supplier_identity_snapshot IS NOT OLD.supplier_identity_snapshot
                      OR NEW.warehouse_id IS NOT OLD.warehouse_id OR NEW.warehouse_name_snapshot IS NOT OLD.warehouse_name_snapshot
                      OR NEW.base_currency IS NOT OLD.base_currency OR NEW.status IS NOT OLD.status
                      OR NEW.gross_minor IS NOT OLD.gross_minor OR NEW.line_discount_minor IS NOT OLD.line_discount_minor
                      OR NEW.document_discount_minor IS NOT OLD.document_discount_minor OR NEW.freight_minor IS NOT OLD.freight_minor
                      OR NEW.vat_amount_minor IS NOT OLD.vat_amount_minor OR NEW.input_vat_credit_minor IS NOT OLD.input_vat_credit_minor
                      OR NEW.input_vat_noncredit_minor IS NOT OLD.input_vat_noncredit_minor OR NEW.final_amount_minor IS NOT OLD.final_amount_minor
                      OR NEW.notes IS NOT OLD.notes OR NEW.created_at IS NOT OLD.created_at OR NEW.created_by_user_id IS NOT OLD.created_by_user_id
                      OR NEW.confirmed_at IS NOT OLD.confirmed_at OR NEW.confirmed_by_user_id IS NOT OLD.confirmed_by_user_id
                      OR NEW.cancelled_at IS NOT OLD.cancelled_at OR NEW.cancelled_by_user_id IS NOT OLD.cancelled_by_user_id
                      OR NEW.cancellation_reason IS NOT OLD.cancellation_reason)
                    BEGIN SELECT RAISE(ABORT,'confirmed purchase invoice is immutable'); END""")
                conn.execute("INSERT OR IGNORE INTO purchase_schema_migrations(version,applied_at,description) VALUES(7,?,?)",
                             (now_text, "افزودن مسیر کنترل‌شده و نسخه‌دار برای ویرایش فاکتور خرید قطعی"))
                conn.execute("PRAGMA user_version=7")
                current = 7
            if current < 8:
                line_columns = {row[1] for row in conn.execute("PRAGMA table_info(purchase_invoice_lines)").fetchall()}
                for name, definition in (
                    ("package_id_snapshot", "TEXT NOT NULL DEFAULT ''"),
                    ("package_name_snapshot", "TEXT NOT NULL DEFAULT ''"),
                    ("package_type_name_snapshot", "TEXT NOT NULL DEFAULT ''"),
                    ("package_content_quantity_snapshot", "TEXT NOT NULL DEFAULT ''"),
                    ("package_content_unit_name_snapshot", "TEXT NOT NULL DEFAULT ''"),
                    ("package_base_quantity_per_package_snapshot", "TEXT NOT NULL DEFAULT ''"),
                ):
                    if name not in line_columns:
                        conn.execute("ALTER TABLE purchase_invoice_lines ADD COLUMN {} {}".format(name, definition))
                conn.execute("INSERT OR IGNORE INTO purchase_schema_migrations(version,applied_at,description) VALUES(8,?,?)",
                             (now_text, "ثبت مشخصات بسته‌بندی کالا به‌صورت snapshot در ردیف فاکتور خرید"))
                conn.execute("PRAGMA user_version=8")
                current = 8
            if current < 9:
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS ix_purchase_invoice_register_status_date "
                    "ON purchase_invoices(is_deleted,status,gregorian_date DESC,created_at DESC,document_no DESC)"
                )
                conn.execute(
                    "INSERT OR IGNORE INTO purchase_schema_migrations(version,applied_at,description) "
                    "VALUES(9,?,?)",
                    (now_text, "بهینه‌سازی ترتیب و فیلتر فهرست فاکتورهای خرید"),
                )
                conn.execute("PRAGMA user_version=9")

    def close(self):
        self.connection.close()


def _weight_unit_factor_to_kg(unit):
    if not unit:
        return None
    configured = unit.get("weight_to_kg_factor")
    if configured not in (None, ""):
        try:
            factor = Decimal(to_standard_decimal_text(configured))
            return factor if factor.is_finite() and factor > 0 else None
        except (InvalidOperation, TypeError, ValueError):
            return None
    name = normalize_persian_display(unit.get("name", "")).replace(" ", "")
    symbol = normalize_persian_display(unit.get("symbol", "")).replace(" ", "").lower()
    if name == "گرم" or symbol == "g":
        return Decimal("0.001")
    if name in ("کیلوگرم", "کیلو") or symbol == "kg":
        return Decimal("1")
    if name == "تن" or symbol in ("t", "ton"):
        return Decimal("1000")
    return None


class PurchaseService(object):
    def __init__(self, database, party_service, catalog_service, inventory_service,
                 numbering_service, financial_setup_service):
        self.database = database
        self.party_service = party_service
        self.catalog_service = catalog_service
        self.inventory_service = inventory_service
        self.numbering_service = numbering_service
        self.financial_setup_service = financial_setup_service
        self.accounting_service = None

    def _snapshot_header(self, payload, actor_user_id="system"):
        data = dict(payload or {})
        supplier_id = str(data.get("supplier_party_id") or "").strip()
        supplier = self.party_service.get_party(supplier_id) if supplier_id else None
        if not supplier or not supplier.get("is_active") or "supplier" not in supplier.get("roles", ()):
            raise PurchaseValidationError("یک تأمین‌کننده فعال از فهرست اشخاص انتخاب کنید.")
        if not str(supplier.get("custom_code") or "").strip():
            ensure_code = getattr(self.party_service, "ensure_custom_code", None)
            if callable(ensure_code):
                ensure_code(supplier_id, actor_user_id=actor_user_id or "system")
                supplier = self.party_service.get_party(supplier_id) or supplier
        warehouse_id = str(data.get("warehouse_id") or "").strip()
        warehouse = self.catalog_service.get_warehouse(warehouse_id) if warehouse_id else None
        if not warehouse or not warehouse.get("is_active"):
            raise PurchaseValidationError("انبار فعال را انتخاب کنید.")
        jalali_date = str(data.get("jalali_date") or "").strip()
        gregorian = _gregorian_date(data.get("gregorian_date"))
        if not jalali_date:
            raise PurchaseValidationError("تاریخ شمسی فاکتور را وارد کنید.")
        settings = self.financial_setup_service.get_settings() or {}
        currency = str(settings.get("base_currency") or "")
        if currency not in ("IRR", "IRT"):
            raise PurchaseValidationError("واحد پول پایه در تنظیمات مالی مشخص نشده است.")
        return {
            "supplier_party_id": supplier_id,
            "supplier_name_snapshot": supplier.get("display_name", ""),
            "supplier_identity_snapshot": supplier.get("national_or_company_id", ""),
            "party_custom_code": normalize_party_code(supplier.get("custom_code") or ""),
            "warehouse_id": warehouse_id,
            "warehouse_name_snapshot": warehouse.get("name", ""),
            "jalali_date": jalali_date, "gregorian_date": gregorian.isoformat(),
            "base_currency": currency,
            "notes": normalize_persian_display(data.get("notes") or "").strip(),
            "date_object": gregorian,
        }

    def _reserve_unique_party_document_number(self, table, document_type, on_date, party_code=None,
                                              reserved_document_no=None):
        """Return a canonical party-coded number unique in the authoritative ledger."""
        code = normalize_party_code(party_code)
        prefix = document_number_prefix(document_type, on_date=on_date, party_code=code)
        rows = self.database.connection.execute(
            "SELECT document_no FROM {} WHERE document_no LIKE ?".format(table),
            (prefix + "%",),
        ).fetchall()
        maximum_used = 0
        for row in rows:
            value = str(row[0] or "")
            if value.startswith(prefix):
                suffix = value[len(prefix):]
                if suffix.isdigit():
                    maximum_used = max(maximum_used, int(suffix))

        candidate = str(reserved_document_no or "").strip()
        candidate_is_canonical = document_number_matches(
            candidate, document_type, on_date=on_date, party_code=code,
        )
        candidate_suffix = int(candidate[len(prefix):]) if candidate_is_canonical else 0
        advance_sequence_for_party(
            self.numbering_service, document_type, party_code=code,
            on_date=on_date, minimum_value=max(maximum_used, candidate_suffix),
        )
        if candidate_is_canonical:
            exists = self.database.connection.execute(
                "SELECT 1 FROM {} WHERE document_no=? LIMIT 1".format(table), (candidate,),
            ).fetchone()
            if not exists and candidate_suffix > maximum_used:
                return candidate

        max_attempts = max(3, len(rows) + 2)
        for _attempt in range(max_attempts):
            candidate = next_number_for_party(
                self.numbering_service, document_type, party_code=code, on_date=on_date,
            )
            if not document_number_matches(candidate, document_type, on_date=on_date, party_code=code):
                continue
            if not self.database.connection.execute(
                    "SELECT 1 FROM {} WHERE document_no=? LIMIT 1".format(table), (candidate,),
            ).fetchone():
                return candidate
        raise PurchaseValidationError(
            "شماره یکتای سند خرید تخصیص داده نشد؛ شماره‌گذاری را بررسی و دوباره تلاش کنید."
        )

    @staticmethod
    def _normalize_transport_cost(raw, leg_code):
        data = dict(raw or {})
        mode = str(data.get("calculation_mode") or "مبلغ ثابت")
        if mode not in ("مبلغ ثابت", "درصد"):
            raise PurchaseValidationError("روش محاسبه هزینه حمل معتبر نیست.")
        input_value = _decimal(data.get("input_value", 0), "هزینه حمل", positive=False)
        basis = _amount(data.get("calculation_basis", 0), "مبنای محاسبه هزینه")
        if mode == "مبلغ ثابت":
            if input_value != input_value.to_integral_value():
                raise PurchaseValidationError("هزینه حمل ثابت باید عدد صحیح در واحد پول پایه باشد.")
            total = int(input_value)
        else:
            if input_value > Decimal("100") or (input_value > 0 and basis <= 0):
                raise PurchaseValidationError("برای هزینه درصدی، مبنای مثبت و نرخ حداکثر ۱۰۰ درصد لازم است.")
            total = int((Decimal(basis) * input_value / Decimal("100")).quantize(Decimal("1"), rounding="ROUND_HALF_UP")) if input_value > 0 else 0
        payer = str(data.get("actual_payer_type") or "فروشگاه")
        bearer = str(data.get("bearer_mode") or payer)
        if payer not in ("فروشگاه", "تأمین‌کننده"):
            raise PurchaseValidationError("پرداخت‌کننده واقعی هزینه حمل معتبر نیست.")
        if bearer not in ("فروشگاه", "تأمین‌کننده", "مشترک"):
            raise PurchaseValidationError("مسئول نهایی هزینه حمل معتبر نیست.")
        allocation_mode = str(data.get("allocation_mode") or "درصد")
        if allocation_mode not in ("درصد", "مبلغ ثابت"):
            raise PurchaseValidationError("روش تقسیم هزینه حمل معتبر نیست.")
        if bearer == "مشترک":
            if allocation_mode == "درصد":
                supplier_pct = _decimal(data.get("supplier_share_percent", 0), "سهم درصدی تأمین‌کننده")
                shop_pct = _decimal(data.get("shop_share_percent", 0), "سهم درصدی فروشگاه")
                if supplier_pct + shop_pct != Decimal("100"):
                    raise PurchaseValidationError("مجموع سهم درصدی تأمین‌کننده و فروشگاه باید دقیقاً ۱۰۰ درصد باشد.")
                supplier_amount = int((Decimal(total) * supplier_pct / Decimal("100")).quantize(Decimal("1"), rounding="ROUND_HALF_UP"))
                shop_amount = total - supplier_amount
            else:
                supplier_amount = _amount(data.get("supplier_share_amount", 0), "سهم ثابت تأمین‌کننده")
                shop_amount = _amount(data.get("shop_share_amount", 0), "سهم ثابت فروشگاه")
                if supplier_amount + shop_amount != total:
                    raise PurchaseValidationError("مجموع سهم‌های ثابت باید دقیقاً برابر کل هزینه حمل باشد.")
                supplier_pct = Decimal(supplier_amount) * Decimal("100") / Decimal(total) if total else Decimal("0")
                shop_pct = Decimal("100") - supplier_pct if total else Decimal("0")
        elif bearer == "تأمین‌کننده":
            supplier_pct, shop_pct, supplier_amount, shop_amount = Decimal("100"), Decimal("0"), total, 0
        else:
            supplier_pct, shop_pct, supplier_amount, shop_amount = Decimal("0"), Decimal("100"), 0, total
        return {
            "id": _id(), "leg_code": leg_code, "calculation_mode": mode,
            "input_value": str(input_value), "calculation_basis": basis, "total_amount": total,
            "actual_payer_type": payer, "bearer_mode": bearer, "allocation_mode": allocation_mode,
            "supplier_share_percent": str(supplier_pct), "shop_share_percent": str(shop_pct),
            "supplier_share_amount": supplier_amount, "shop_share_amount": shop_amount,
            "notes": normalize_persian_display(data.get("notes") or "").strip(),
        }

    def _snapshot_transport_costs(self, payload):
        raw = (payload or {}).get("transport_costs") or {}
        # Backward compatibility for earlier Stage 9 draft forms: the single
        # freight field is treated as a fixed first-leg amount borne by the shop.
        if not raw:
            legacy = _amount((payload or {}).get("freight_minor", 0), "هزینه حمل")
            raw = {"to_depot": {"calculation_mode": "مبلغ ثابت", "input_value": legacy,
                                "actual_payer_type": "فروشگاه", "bearer_mode": "فروشگاه"}}
        result = [self._normalize_transport_cost(raw.get(code, {}), code)
                  for code in ("to_depot", "depot_to_warehouse")]
        # Only freight the supplier actually paid and the shop must reimburse
        # belongs in supplier payable. Shop-paid freight is a shop cash expense;
        # supplier-paid freight borne by the shop is capitalized separately.
        supplier_payable_freight = sum(
            int(item.get("shop_share_amount") or 0)
            for item in result if item.get("actual_payer_type") == "تأمین‌کننده"
        )
        return result, supplier_payable_freight

    @staticmethod
    def _insert_transport_costs(conn, invoice_id, costs):
        for cost in costs:
            conn.execute("""INSERT INTO purchase_transport_costs(
                id,invoice_id,leg_code,calculation_mode,input_value,calculation_basis,total_amount,
                actual_payer_type,bearer_mode,allocation_mode,supplier_share_percent,shop_share_percent,
                supplier_share_amount,shop_share_amount,notes
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (cost["id"], str(invoice_id), cost["leg_code"], cost["calculation_mode"], cost["input_value"],
                 cost["calculation_basis"], cost["total_amount"], cost["actual_payer_type"],
                 cost["bearer_mode"], cost["allocation_mode"], cost["supplier_share_percent"],
                 cost["shop_share_percent"], cost["supplier_share_amount"], cost["shop_share_amount"], cost["notes"]))

    def _snapshot_lines(self, raw_lines, allow_legacy_missing_weight=False):
        if not raw_lines:
            raise PurchaseValidationError("فاکتور خرید باید دست‌کم یک ردیف کالا داشته باشد.")
        lines = []
        calculation_lines = []
        for index, raw in enumerate(raw_lines, 1):
            item = dict(raw or {})
            product_id = str(item.get("product_id") or "").strip()
            product = self.catalog_service.get_product(product_id) if product_id else None
            if not product or not product.get("is_active"):
                raise PurchaseValidationError("کالای ردیف {} انتخاب نشده یا غیرفعال است.".format(index))
            package_id = str(item.get("package_id_snapshot") or item.get("package_id") or "").strip()
            package_record = None
            if package_id:
                package_list = self.catalog_service.get_product_packages(product_id, flow_type="خرید", active_only=True)
                package_record = next((p for p in package_list if str(p.get("id")) == package_id), None)
                if not package_record:
                    raise PurchaseValidationError("بسته‌بندی انتخاب‌شده برای خرید این کالا فعال یا معتبر نیست.")
                unit_id = str(package_record.get("count_unit_id") or item.get("purchase_unit_id") or product.get("base_unit_id") or "").strip()
            else:
                unit_id = str(item.get("purchase_unit_id") or product.get("base_unit_id") or "").strip()
            unit_option = next((u for u in product.get("units", ())
                                if str(u.get("unit_id")) == unit_id and u.get("is_active", 1)), None)
            if unit_option is None:
                selected_catalog_unit = self.catalog_service.get_unit(unit_id)
                if not selected_catalog_unit or not selected_catalog_unit.get("is_active", 1):
                    raise PurchaseValidationError("واحد بسته‌بندی انتخاب‌شده فعال یا معتبر نیست.")
                unit_option = {
                    "unit_id": unit_id, "unit_name": selected_catalog_unit.get("name", ""),
                    "unit_symbol": selected_catalog_unit.get("symbol", ""),
                    "dimension": selected_catalog_unit.get("dimension", ""),
                    "conversion_mode": "ثابت" if unit_id == str(product.get("base_unit_id")) else "متغیر",
                    "factor_to_base": "1" if unit_id == str(product.get("base_unit_id")) else None,
                    "is_active": 1,
                }
            purchase_qty = _decimal(item.get("purchase_quantity"), "مقدار خرید ردیف {}".format(index), positive=True)
            mode = unit_option.get("conversion_mode") or "ثابت"
            factor = unit_option.get("factor_to_base")
            base_unit = self.catalog_service.get_unit(product["base_unit_id"])
            if not base_unit:
                raise PurchaseValidationError("واحد پایه کالا پیدا نشد.")
            unit_name = unit_option.get("unit_name") or unit_option.get("unit_symbol") or base_unit.get("name")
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
            price_basis_mode = str(item.get("price_basis_mode") or (
                "بسته‌بندی" if allow_legacy_missing_weight else "وزن"
            ))
            if price_basis_mode not in ("وزن", "بسته‌بندی"):
                raise PurchaseValidationError("مبنای قیمت ردیف معتبر نیست.")
            raw_weight = item.get("purchase_weight_value_snapshot", item.get("purchase_weight_value", ""))
            raw_weight_unit_id = str(item.get("purchase_weight_unit_id") or "").strip()
            weight_unit = self.catalog_service.get_unit(raw_weight_unit_id) if raw_weight_unit_id else None
            if package_record and base_unit.get("dimension") == "وزن":
                package_content_unit = self.catalog_service.get_unit(package_record.get("content_unit_id")) or {}
                if package_content_unit.get("dimension") == "وزن":
                    raw_weight = _decimal_text(purchase_qty * Decimal(str(package_record.get("content_quantity") or "0")))
                    weight_unit = package_content_unit
            if not str(raw_weight or "").strip():
                # A package unit that is itself a mass unit is already a measured
                # weight; using its quantity is exact (e.g. 48.5 kg), not a
                # guessed carton conversion. Otherwise, only legacy records may
                # be read without the independent weight snapshot.
                package_catalog_unit = self.catalog_service.get_unit(unit_id)
                package_is_mass = bool(package_catalog_unit and package_catalog_unit.get("dimension") == "وزن")
                if package_is_mass:
                    raw_weight = item.get("purchase_quantity")
                    weight_unit = package_catalog_unit
                elif allow_legacy_missing_weight or price_basis_mode == "بسته‌بندی":
                    if base_unit.get("dimension") == "وزن":
                        raw_weight = item.get("base_quantity") or ""
                        weight_unit = base_unit
                    else:
                        raw_weight = ""
                        weight_unit = None
                else:
                    raise PurchaseValidationError("وزن واقعی کالا را مستقل از نوع بسته‌بندی وارد و واحد وزن را انتخاب کنید.")
            if str(raw_weight or "").strip():
                weight_value = _decimal(raw_weight, "وزن واقعی ردیف {}".format(index), positive=True)
                if not weight_unit or not weight_unit.get("is_active", 1) or weight_unit.get("dimension") != "وزن":
                    raise PurchaseValidationError("واحد وزن واقعی باید از واحدهای فعال گروه وزن انتخاب شود.")
                weight_value_snapshot = str(weight_value)
                weight_unit_id = str(weight_unit.get("id") or "")
                weight_unit_name = weight_unit.get("name", "")
            else:
                # Legacy non-mass product records are retained verbatim and
                # shown with an empty historical weight; new forms always
                # submit an independent measured weight.
                weight_value = None
                weight_value_snapshot = ""
                weight_unit_id = ""
                weight_unit_name = ""

            if price_basis_mode == "وزن" and weight_value is None:
                raise PurchaseValidationError("برای قیمت‌گذاری وزنی، وزن واقعی و واحد وزن الزامی است.")

            # A document line always stores packaging quantity and real weight
            # as two independent measurements. Only the product's stock base
            # quantity is derived here: mass-based products use the real
            # measured weight, while count/volume/etc. products use a valid
            # product conversion. No guessed package-to-weight ratio is used.
            if package_record:
                base_qty = purchase_qty * Decimal(str(package_record.get("content_base_quantity") or "0"))
                if base_qty <= 0:
                    raise PurchaseValidationError("ضریب تبدیل بسته‌بندی به واحد پایهٔ کالا معتبر نیست.")
            elif base_unit.get("dimension") == "وزن" and weight_value is not None:
                weight_factor = _weight_unit_factor_to_kg(weight_unit)
                base_factor = _weight_unit_factor_to_kg(base_unit)
                if str(weight_unit.get("id")) == str(base_unit.get("id")):
                    weight_factor = base_factor = Decimal("1")
                if weight_factor is None or base_factor is None or base_factor <= 0:
                    raise PurchaseValidationError(
                        "برای واحد وزن سفارشی، ضریب تبدیل به کیلوگرم را در مدیریت واحدها تعریف کنید."
                    )
                base_qty = weight_value * weight_factor / base_factor
            elif base_unit.get("dimension") == "وزن" and (allow_legacy_missing_weight or price_basis_mode == "بسته‌بندی"):
                base_qty = _decimal(item.get("base_quantity"), "مقدار پایه قدیمی", positive=True)
            elif mode == "متغیر" and base_unit.get("dimension") != "وزن":
                actual_base_raw = item.get("actual_base_quantity")
                base_qty = (_decimal(actual_base_raw, "مقدار واقعی به واحد پایه ردیف {}".format(index), positive=True)
                            if str(actual_base_raw or "").strip() else Decimal("0"))
            elif str(unit_id) == str(product.get("base_unit_id")):
                base_qty = purchase_qty
                mode, factor = "ثابت", "1"
            elif mode == "ثابت" and factor not in (None, ""):
                base_qty = purchase_qty * Decimal(str(factor))
            else:
                # The line remains valid for a draft/proforma, but cannot be
                # posted to stock until its non-weight base-unit conversion is
                # defined. This avoids inventing a count-per-carton ratio.
                base_qty = Decimal("0")
            unit_price = _amount(item.get("unit_price_minor"), "قیمت واحد")
            line_discount = _amount(item.get("line_discount_minor", 0), "تخفیف ردیف")
            category = str(item.get("tax_category") or "taxable")
            vat_getter = getattr(self.financial_setup_service, "get_effective_vat_rate", None) or getattr(self.financial_setup_service, "get_vat_rate", None)
            vat_rate = str(vat_getter() if callable(vat_getter) else (item.get("vat_rate_snapshot") or "10"))
            eligible = bool(item.get("input_credit_eligible", True))
            notes = normalize_persian_display(item.get("notes") or "").strip()
            line = {
                "id": _id(), "line_no": index,
                "product_id": product_id, "product_code_snapshot": product.get("product_code", ""),
                "product_name_snapshot": product.get("name", ""),
                "purchase_unit_id": unit_id, "purchase_unit_name_snapshot": unit_name,
                "conversion_mode": mode, "factor_to_base_snapshot": str(factor) if factor is not None else None,
                "purchase_quantity": _decimal_text(purchase_qty), "base_unit_id": product["base_unit_id"],
                "base_unit_name_snapshot": base_unit.get("name", ""), "base_quantity": _decimal_text(base_qty),
                "purchase_weight_value_snapshot": _decimal_text(weight_value) if weight_value is not None else "",
                "purchase_weight_unit_id": weight_unit_id,
                "purchase_weight_unit_name_snapshot": weight_unit_name,
                "cargo_mark": normalize_persian_display(item.get("cargo_mark") or "").strip(),
                "price_basis_mode": price_basis_mode,
                "package_id_snapshot": str(package_record.get("id") or "") if package_record else "",
                "package_name_snapshot": package_name_snapshot,
                "package_type_name_snapshot": package_type_name_snapshot,
                "package_content_quantity_snapshot": package_content_quantity_snapshot,
                "package_content_unit_name_snapshot": package_content_unit_name_snapshot,
                "package_base_quantity_per_package_snapshot": package_base_quantity_per_package_snapshot,
                "unit_price_minor": unit_price, "line_discount_minor": line_discount,
                "tax_category": category, "vat_rate_snapshot": vat_rate,
                "input_credit_eligible": eligible, "notes": notes,
            }
            lines.append(line)
            calculation_lines.append({
                "product_id": product_id, "quantity": purchase_qty,
                # Price is always per selected weight unit, independent of the
                # packaging unit (carton, sack, pack, etc.). Legacy rows that
                # have no weight snapshot retain their historical package basis.
                "pricing_quantity": (weight_value if price_basis_mode == "وزن" else purchase_qty),
                "pricing_unit_code": (weight_unit_name if price_basis_mode == "وزن" else unit_name),
                "unit_code": unit_name, "unit_price_minor": unit_price,
                "line_discount_minor": line_discount, "tax_category": category,
                "vat_rate_snapshot": vat_rate, "input_credit_eligible": eligible,
            })
        return lines, calculation_lines

    @guard_payload(PurchaseValidationError)
    def create_draft(self, payload, actor_user_id, reserved_document_no=None, source_proforma_id=None):
        header = self._snapshot_header(payload, actor_user_id=actor_user_id)
        lines, calc_lines = self._snapshot_lines(payload.get("lines") or ())
        discount = _amount(payload.get("document_discount_minor", 0), "تخفیف کل")
        transport_costs, freight = self._snapshot_transport_costs(payload)
        totals = calculate_purchase_invoice(calc_lines, discount, freight)
        # Allocation and VAT are saved as immutable snapshots on each line.
        for line, normalized in zip(lines, totals["lines"]):
            line.update({
                "gross_minor": normalized["gross_minor"],
                "document_discount_allocated_minor": normalized["document_discount_allocated_minor"],
                "net_tax_basis_minor": normalized["net_tax_basis_minor"],
                "vat_amount_minor": normalized["vat_amount_minor"],
            })
        doc_no = self._reserve_unique_party_document_number(
            "purchase_invoices", "purchase_invoice", header["date_object"],
            party_code=header.get("party_custom_code", ""),
            reserved_document_no=reserved_document_no,
        )
        invoice_id, now = _id(), _now()
        with self.database.transaction() as conn:
            conn.execute("""INSERT INTO purchase_invoices(
                id,document_no,jalali_date,gregorian_date,supplier_party_id,supplier_name_snapshot,
                supplier_identity_snapshot,warehouse_id,warehouse_name_snapshot,base_currency,status,
                gross_minor,line_discount_minor,document_discount_minor,freight_minor,vat_amount_minor,
                input_vat_credit_minor,input_vat_noncredit_minor,final_amount_minor,notes,inventory_sync_status,
                created_at,updated_at,created_by_user_id,updated_by_user_id,source_proforma_id
            ) VALUES(?,?,?,?,?,?,?,?,?,?,'پیش‌نویس',?,?,?,?,?,?,?,?,?,'بدون نیاز',?,?,?,?,?)""",
                (invoice_id, doc_no, header["jalali_date"], header["gregorian_date"],
                 header["supplier_party_id"], header["supplier_name_snapshot"], header["supplier_identity_snapshot"],
                 header["warehouse_id"], header["warehouse_name_snapshot"], header["base_currency"],
                 totals["gross_minor"], totals["line_discount_minor"], totals["document_discount_minor"],
                 totals["freight_minor"], totals["vat_amount_minor"], totals["input_vat_credit_minor"],
                 totals["input_vat_noncredit_minor"], totals["final_amount_minor"], header["notes"],
                 now, now, str(actor_user_id), str(actor_user_id), str(source_proforma_id or "")))
            self._insert_lines(conn, invoice_id, lines)
            self._insert_transport_costs(conn, invoice_id, transport_costs)
            self._audit(conn, "خرید", invoice_id, actor_user_id, "ایجاد پیش‌نویس", {"document_no": doc_no}, now)
        return self.get_invoice(invoice_id)

    def create_proforma(self, payload, actor_user_id, reserved_document_no=None):
        """Create a purchase proforma; it never affects inventory or accounting."""
        header = self._snapshot_header(payload, actor_user_id=actor_user_id)
        valid_until = _normalize_valid_until(payload.get("valid_until"), header["date_object"])
        lines, calc_lines = self._snapshot_lines(payload.get("lines") or ())
        discount = _amount(payload.get("document_discount_minor", 0), "تخفیف کل")
        transport_costs, freight = self._snapshot_transport_costs(payload)
        totals = calculate_purchase_invoice(calc_lines, discount, freight)
        for line, normalized in zip(lines, totals["lines"]):
            line.update({
                "gross_minor": normalized["gross_minor"],
                "document_discount_allocated_minor": normalized["document_discount_allocated_minor"],
                "net_tax_basis_minor": normalized["net_tax_basis_minor"],
                "vat_amount_minor": normalized["vat_amount_minor"],
            })
        doc_no = self._reserve_unique_party_document_number(
            "purchase_proformas", "purchase_proforma", header["date_object"],
            party_code=header.get("party_custom_code", ""),
            reserved_document_no=reserved_document_no,
        )
        normalized_payload = {
            "supplier_party_id": header["supplier_party_id"],
            "warehouse_id": header["warehouse_id"],
            "jalali_date": header["jalali_date"],
            "gregorian_date": header["gregorian_date"],
            "notes": header["notes"],
            "document_discount_minor": discount,
            "lines": [dict(item) for item in lines],
            "transport_costs": dict(payload.get("transport_costs") or {}),
            "valid_until": valid_until,
        }
        # Replace the VAT rate in the saved payload with the server-controlled snapshot.
        for raw_line in normalized_payload["lines"]:
            raw_line["vat_rate_snapshot"] = str((getattr(self.financial_setup_service, "get_effective_vat_rate", self.financial_setup_service.get_vat_rate)() if self.financial_setup_service else "10"))
        now, proforma_id = _now(), _id()
        with self.database.transaction() as conn:
            conn.execute("""INSERT INTO purchase_proformas(
                id,document_no,jalali_date,gregorian_date,supplier_party_id,supplier_name_snapshot,
                supplier_identity_snapshot,warehouse_id,warehouse_name_snapshot,base_currency,status,
                gross_minor,line_discount_minor,document_discount_minor,freight_minor,vat_amount_minor,
                final_amount_minor,valid_until,notes,payload_json,created_at,updated_at,created_by_user_id,updated_by_user_id
            ) VALUES(?,?,?,?,?,?,?,?,?,?,'پیش‌نویس',?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (proforma_id, doc_no, header["jalali_date"], header["gregorian_date"],
                 header["supplier_party_id"], header["supplier_name_snapshot"], header["supplier_identity_snapshot"],
                 header["warehouse_id"], header["warehouse_name_snapshot"], header["base_currency"],
                 totals["gross_minor"], totals["line_discount_minor"], totals["document_discount_minor"],
                 totals["freight_minor"], totals["vat_amount_minor"], totals["final_amount_minor"],
                 valid_until, header["notes"],
                 json.dumps(normalized_payload, ensure_ascii=False), now, now, str(actor_user_id), str(actor_user_id)))
            self._audit(conn, "پیش‌فاکتور خرید", proforma_id, actor_user_id, "ایجاد پیش‌نویس", {"document_no": doc_no}, now)
        return self.get_proforma(proforma_id)

    def update_proforma_draft(self, proforma_id, payload, actor_user_id):
        existing = self.get_proforma(proforma_id)
        if not existing or existing.get("status") != "پیش‌نویس":
            raise PurchaseValidationError("فقط پیش‌نویس پیش‌فاکتور خرید قابل ویرایش است.")
        header = self._snapshot_header(payload, actor_user_id=actor_user_id)
        valid_until = _normalize_valid_until(payload.get("valid_until"), header["date_object"])
        lines, calc_lines = self._snapshot_lines(payload.get("lines") or ())
        discount = _amount(payload.get("document_discount_minor", 0), "تخفیف کل")
        transport_costs, freight = self._snapshot_transport_costs(payload)
        totals = calculate_purchase_invoice(calc_lines, discount, freight)
        normalized_payload = {
            "supplier_party_id": header["supplier_party_id"], "warehouse_id": header["warehouse_id"],
            "jalali_date": header["jalali_date"], "gregorian_date": header["gregorian_date"],
            "notes": header["notes"], "document_discount_minor": discount,
            "lines": [dict(item) for item in lines],
            "transport_costs": dict(payload.get("transport_costs") or {}),
            "valid_until": valid_until,
        }
        configured_rate = str((getattr(self.financial_setup_service, "get_effective_vat_rate", self.financial_setup_service.get_vat_rate)() if self.financial_setup_service else "10"))
        for raw_line in normalized_payload["lines"]:
            raw_line["vat_rate_snapshot"] = configured_rate
        now = _now()
        with self.database.transaction() as conn:
            row = conn.execute("SELECT status,document_no FROM purchase_proformas WHERE id=?", (str(proforma_id),)).fetchone()
            if not row or row["status"] != "پیش‌نویس":
                raise PurchaseValidationError("پیش‌فاکتور در همین زمان صادر یا لغو شده است؛ فهرست را به‌روزرسانی کنید.")
            previous_document_no = str(row["document_no"] or "")
            document_no = previous_document_no
            if not document_number_matches(
                    document_no, "purchase_proforma", on_date=header["date_object"],
                    party_code=header.get("party_custom_code", "")):
                document_no = self._reserve_unique_party_document_number(
                    "purchase_proformas", "purchase_proforma", header["date_object"],
                    party_code=header.get("party_custom_code", ""),
                )
            conn.execute("""UPDATE purchase_proformas SET document_no=?,jalali_date=?,gregorian_date=?,supplier_party_id=?,
                supplier_name_snapshot=?,supplier_identity_snapshot=?,warehouse_id=?,warehouse_name_snapshot=?,
                base_currency=?,gross_minor=?,line_discount_minor=?,document_discount_minor=?,freight_minor=?,
                vat_amount_minor=?,final_amount_minor=?,valid_until=?,notes=?,payload_json=?,updated_at=?,updated_by_user_id=?
                WHERE id=? AND status='پیش‌نویس'""",
                (document_no, header["jalali_date"], header["gregorian_date"], header["supplier_party_id"],
                 header["supplier_name_snapshot"], header["supplier_identity_snapshot"], header["warehouse_id"],
                 header["warehouse_name_snapshot"], header["base_currency"], totals["gross_minor"],
                 totals["line_discount_minor"], totals["document_discount_minor"], totals["freight_minor"],
                 totals["vat_amount_minor"], totals["final_amount_minor"], normalized_payload["valid_until"],
                 header["notes"], json.dumps(normalized_payload, ensure_ascii=False), now,
                 str(actor_user_id), str(proforma_id)))
            audit_details = {"line_count": len(lines), "document_no": document_no}
            if document_no != previous_document_no:
                audit_details["previous_document_no"] = previous_document_no
            self._audit(conn, "پیش‌فاکتور خرید", proforma_id, actor_user_id, "ویرایش پیش‌نویس", audit_details, now)
        return self.get_proforma(proforma_id)

    def get_proforma(self, proforma_id):
        row = self.database.connection.execute("SELECT * FROM purchase_proformas WHERE id=?", (str(proforma_id),)).fetchone()
        if not row:
            return None
        item = dict(row)
        payload = json.loads(item.get("payload_json") or "{}")
        item.update(payload)
        item["document_discount_minor"] = int(item.get("document_discount_minor") or 0)
        raw_lines = list(payload.get("lines") or ())
        normalized_lines, calculation_lines = self._snapshot_lines(raw_lines, allow_legacy_missing_weight=True)
        raw_costs = payload.get("transport_costs") or {}
        normalized_costs, freight = self._snapshot_transport_costs(payload)
        totals = calculate_purchase_invoice(calculation_lines,
            _amount(payload.get("document_discount_minor", 0), "تخفیف کل"), freight)
        for line, normalized in zip(normalized_lines, totals["lines"]):
            line.update({
                "gross_minor": normalized["gross_minor"],
                "document_discount_allocated_minor": normalized["document_discount_allocated_minor"],
                "net_tax_basis_minor": normalized["net_tax_basis_minor"],
                "vat_amount_minor": normalized["vat_amount_minor"],
            })
            base_unit = self.catalog_service.get_unit(line.get("base_unit_id")) if line.get("base_unit_id") else None
            line["base_unit_dimension_snapshot"] = (base_unit or {}).get("dimension", "")
        item["lines"] = normalized_lines
        item["transport_costs"] = normalized_costs
        return item

    def list_proformas(self, search="", status="همه"):
        clauses, args = [], []
        if status == "حذف‌شده":
            clauses.append("is_deleted=1")
        else:
            clauses.append("is_deleted=0")
            if status in ("پیش‌نویس", "صادرشده", "تبدیل‌شده", "لغوشده"):
                clauses.append("status=?"); args.append(status)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        rows = [dict(r) for r in self.database.connection.execute(
            "SELECT * FROM purchase_proformas{} ORDER BY gregorian_date DESC,created_at DESC,document_no DESC".format(where), args).fetchall()]
        if str(search or "").strip():
            filtered = []
            for row in rows:
                header_match = search_matches(
                    search, row.get("document_no"), row.get("supplier_name_snapshot"),
                    row.get("warehouse_name_snapshot"), row.get("notes"), row.get("jalali_date"),
                    row.get("valid_until"), row.get("status"),
                )
                if not header_match:
                    details = self.get_proforma(row["id"]) or {}
                    product_values = []
                    for line in details.get("lines", ()):
                        product_values.extend((line.get("product_name_snapshot"), line.get("product_code_snapshot"),
                                               line.get("purchase_unit_name_snapshot"), line.get("base_unit_name_snapshot")))
                    header_match = search_matches(search, *product_values)
                if header_match:
                    filtered.append(row)
            rows = filtered
        return rows

    def issue_proforma(self, proforma_id, actor_user_id):
        now = _now()
        with self.database.transaction() as conn:
            row = conn.execute("SELECT status,document_no,valid_until,gregorian_date FROM purchase_proformas WHERE id=?", (str(proforma_id),)).fetchone()
            if not row or row["status"] != "پیش‌نویس":
                raise PurchaseValidationError("فقط پیش‌نویس پیش‌فاکتور قابل صدور است.")
            _normalize_valid_until(row["valid_until"], _gregorian_date(row["gregorian_date"]), required=True)
            conn.execute("UPDATE purchase_proformas SET status='صادرشده',updated_at=?,updated_by_user_id=? WHERE id=?",
                         (now, str(actor_user_id), str(proforma_id)))
            self._audit(conn, "پیش‌فاکتور خرید", proforma_id, actor_user_id, "صدور", {"document_no": row["document_no"]}, now)
        return self.get_proforma(proforma_id)

    def cancel_proforma(self, proforma_id, actor_user_id, reason):
        reason = normalize_persian_display(reason or "").strip()
        if len(reason) < 5:
            raise PurchaseValidationError("علت لغو پیش‌فاکتور باید حداقل پنج نویسه باشد.")
        now = _now()
        with self.database.transaction() as conn:
            row = conn.execute("SELECT status FROM purchase_proformas WHERE id=?", (str(proforma_id),)).fetchone()
            if not row or row["status"] not in ("پیش‌نویس", "صادرشده"):
                raise PurchaseValidationError("این پیش‌فاکتور قابل لغو نیست.")
            conn.execute("UPDATE purchase_proformas SET status='لغوشده',cancellation_reason=?,updated_at=?,updated_by_user_id=? WHERE id=?",
                         (reason, now, str(actor_user_id), str(proforma_id)))
            self._audit(conn, "پیش‌فاکتور خرید", proforma_id, actor_user_id, "لغو", {"reason": reason}, now)
        return self.get_proforma(proforma_id)

    def delete_proforma(self, proforma_id, actor_user_id):
        """Hide a non-converted proforma without physically deleting its history."""
        now = _now()
        with self.database.transaction() as conn:
            row = conn.execute("SELECT status,is_deleted,document_no FROM purchase_proformas WHERE id=?", (str(proforma_id),)).fetchone()
            if not row or row["is_deleted"]:
                raise PurchaseValidationError("پیش‌فاکتور پیدا نشد یا قبلاً حذف شده است.")
            if row["status"] not in ("پیش‌نویس", "صادرشده"):
                raise PurchaseValidationError("پیش‌فاکتور تبدیل‌شده قابل حذف نیست؛ سابقه آن باید حفظ شود.")
            conn.execute("UPDATE purchase_proformas SET is_deleted=1,deleted_at=?,deleted_by_user_id=?,updated_at=?,updated_by_user_id=? WHERE id=?",
                         (now, str(actor_user_id), now, str(actor_user_id), str(proforma_id)))
            self._audit(conn, "پیش‌فاکتور خرید", proforma_id, actor_user_id, "حذف", {"document_no": row["document_no"], "soft_delete": True}, now)
        return True

    def convert_proforma(self, proforma_id, actor_user_id):
        existing_proforma = self.get_proforma(proforma_id)
        if not existing_proforma:
            raise PurchaseValidationError("پیش‌فاکتور خرید پیدا نشد.")
        if existing_proforma.get("status") == "تبدیل‌شده":
            invoice = self.database.connection.execute(
                "SELECT id FROM purchase_invoices WHERE source_proforma_id=?", (str(proforma_id),)).fetchone()
            if invoice:
                return self.get_invoice(invoice["id"])
            raise PurchaseValidationError("وضعیت تبدیل پیش‌فاکتور نامعتبر است؛ به پشتیبانی مراجعه کنید.")
        if existing_proforma.get("status") != "صادرشده":
            raise PurchaseValidationError("ابتدا پیش‌فاکتور را صادر کنید؛ فقط پیش‌فاکتور صادرشده قابل تبدیل است.")
        payload = json.loads(existing_proforma.get("payload_json") or "{}")
        # Pre-0.10.1 proformas stored unit prices per package.  Preserve that
        # historical interpretation when converting them; new proformas carry
        # an explicit "وزن" pricing-basis snapshot.
        for stored_line in payload.get("lines") or ():
            if not stored_line.get("price_basis_mode"):
                stored_line["price_basis_mode"] = "بسته‌بندی"
        date_object = _gregorian_date(payload.get("gregorian_date"))
        with self.database.transaction() as conn:
            prior = conn.execute("SELECT id FROM purchase_invoices WHERE source_proforma_id=?", (str(proforma_id),)).fetchone()
        if prior:
            invoice = self.get_invoice(prior["id"])
        else:
            invoice = self.create_draft(payload, actor_user_id,
                reserved_document_no=None, source_proforma_id=str(proforma_id))
        now = _now()
        with self.database.transaction() as conn:
            conn.execute("UPDATE purchase_proformas SET status='تبدیل‌شده',converted_invoice_id=?,updated_at=?,updated_by_user_id=? WHERE id=? AND status='صادرشده'",
                         (invoice["id"], now, str(actor_user_id), str(proforma_id)))
            self._audit(conn, "پیش‌فاکتور خرید", proforma_id, actor_user_id, "تبدیل به فاکتور خرید",
                        {"invoice_id": invoice["id"], "document_no": invoice["document_no"]}, now)
        return self.get_invoice(invoice["id"])

    def preview_final_amount(self, payload):
        """Calculate a proposed purchase total without persisting or changing stock."""
        _header = self._snapshot_header(payload)
        _lines, calculation_lines = self._snapshot_lines(payload.get("lines") or ())
        discount = _amount(payload.get("document_discount_minor", 0), "تخفیف کل")
        _transport_costs, freight = self._snapshot_transport_costs(payload)
        return int(calculate_purchase_invoice(calculation_lines, discount, freight)["final_amount_minor"])

    @guard_document('purchase_invoices', 'invoice_id', PurchaseValidationError)
    def update_draft(self, invoice_id, payload, actor_user_id):
        """Replace an editable draft snapshot; confirmed records remain immutable."""
        existing = self.get_invoice(invoice_id)
        if not existing or existing.get("status") != "پیش‌نویس":
            raise PurchaseValidationError("فقط پیش‌نویس خرید قابل ویرایش است.")
        header = self._snapshot_header(payload, actor_user_id=actor_user_id)
        lines, calc_lines = self._snapshot_lines(payload.get("lines") or ())
        discount = _amount(payload.get("document_discount_minor", 0), "تخفیف کل")
        transport_costs, freight = self._snapshot_transport_costs(payload)
        totals = calculate_purchase_invoice(calc_lines, discount, freight)
        for line, normalized in zip(lines, totals["lines"]):
            line.update({
                "gross_minor": normalized["gross_minor"],
                "document_discount_allocated_minor": normalized["document_discount_allocated_minor"],
                "net_tax_basis_minor": normalized["net_tax_basis_minor"],
                "vat_amount_minor": normalized["vat_amount_minor"],
            })
        now = _now()
        with self.database.transaction() as conn:
            row = conn.execute("SELECT status,document_no FROM purchase_invoices WHERE id=?", (str(invoice_id),)).fetchone()
            if not row or row["status"] != "پیش‌نویس":
                raise PurchaseValidationError("پیش‌نویس در همین زمان قطعی شده یا تغییر وضعیت داده است؛ دوباره فهرست را به‌روزرسانی کنید.")
            previous_document_no = str(row["document_no"] or "")
            document_no = previous_document_no
            if not document_number_matches(
                    document_no, "purchase_invoice", on_date=header["date_object"],
                    party_code=header.get("party_custom_code", "")):
                document_no = self._reserve_unique_party_document_number(
                    "purchase_invoices", "purchase_invoice", header["date_object"],
                    party_code=header.get("party_custom_code", ""),
                )
            # Preserve old line identities: confirmed purchase stock sources and
            # audit references can point to these rows. Negative line numbers mark
            # historical snapshots; only positive rows belong to the current draft.
            active_lines = conn.execute(
                "SELECT id FROM purchase_invoice_lines WHERE invoice_id=? AND line_no>0 ORDER BY line_no",
                (str(invoice_id),),
            ).fetchall()
            minimum_line_no = int(conn.execute(
                "SELECT COALESCE(MIN(line_no),0) FROM purchase_invoice_lines WHERE invoice_id=?",
                (str(invoice_id),),
            ).fetchone()[0] or 0)
            archive_line_no = min(-1, minimum_line_no - 1)
            for offset, old_line in enumerate(active_lines):
                conn.execute("UPDATE purchase_invoice_lines SET line_no=? WHERE id=?",
                             (archive_line_no - offset, str(old_line["id"])))
            conn.execute("DELETE FROM purchase_transport_costs WHERE invoice_id=?", (str(invoice_id),))
            conn.execute("""UPDATE purchase_invoices SET document_no=?,jalali_date=?,gregorian_date=?,supplier_party_id=?,
                supplier_name_snapshot=?,supplier_identity_snapshot=?,warehouse_id=?,warehouse_name_snapshot=?,
                base_currency=?,gross_minor=?,line_discount_minor=?,document_discount_minor=?,freight_minor=?,
                vat_amount_minor=?,input_vat_credit_minor=?,input_vat_noncredit_minor=?,final_amount_minor=?,
                notes=?,updated_at=?,updated_by_user_id=? WHERE id=? AND status='پیش‌نویس'""",
                (document_no, header["jalali_date"], header["gregorian_date"], header["supplier_party_id"],
                 header["supplier_name_snapshot"], header["supplier_identity_snapshot"], header["warehouse_id"],
                 header["warehouse_name_snapshot"], header["base_currency"], totals["gross_minor"],
                 totals["line_discount_minor"], totals["document_discount_minor"], totals["freight_minor"],
                 totals["vat_amount_minor"], totals["input_vat_credit_minor"], totals["input_vat_noncredit_minor"],
                 totals["final_amount_minor"], header["notes"], now, str(actor_user_id), str(invoice_id)))
            self._insert_lines(conn, str(invoice_id), lines)
            self._insert_transport_costs(conn, str(invoice_id), transport_costs)
            audit_details = {"document_no": document_no, "line_count": len(lines)}
            if document_no != previous_document_no:
                audit_details["previous_document_no"] = previous_document_no
            self._audit(conn, "خرید", invoice_id, actor_user_id, "ویرایش پیش‌نویس", audit_details, now)
        return self.get_invoice(invoice_id)

    @guard_document('purchase_invoices', 'invoice_id', PurchaseValidationError)
    def revise_confirmed_invoice(self, invoice_id, payload, actor_user_id, reason):
        """Versioned correction of a confirmed purchase invoice.

        If a previous attempt already reversed inventory and archived its prior
        snapshot but stopped before confirmation, the same revision is resumed.
        This avoids the old status-guard failure and prevents a second reversal.
        """
        reason = normalize_persian_display(reason or "").strip()
        if len(reason) < 5:
            raise PurchaseValidationError("علت اصلاح فاکتور قطعی باید حداقل پنج نویسه باشد.")
        existing = self.get_invoice(invoice_id)
        if not existing:
            raise PurchaseValidationError("فاکتور خرید پیدا نشد؛ فهرست را تازه‌سازی کنید.")
        pending_revision = self.get_pending_confirmed_revision(invoice_id) if existing.get("status") == "پیش‌نویس" else None
        resuming = bool(pending_revision)
        if existing.get("status") != "تأییدشده" and not resuming:
            raise PurchaseValidationError(
                "این فاکتور قطعی نیست یا اصلاح نیمه‌تمامی برای ادامه ندارد؛ وضعیت فاکتور را تازه‌سازی کنید."
            )
        if self.database.connection.execute(
                "SELECT 1 FROM purchase_returns WHERE purchase_invoice_id=? AND status='تأییدشده' LIMIT 1",
                (str(invoice_id),)).fetchone():
            raise PurchaseValidationError("برای این فاکتور برگشت خرید ثبت شده است؛ ابتدا باید سند برگشت تعیین تکلیف شود.")
        if not resuming:
            pending = self.database.connection.execute(
                "SELECT COUNT(*) FROM purchase_outbox WHERE reference_id=? AND status<>'ثبت‌شده'",
                (str(invoice_id),)).fetchone()[0]
            if pending or existing.get("inventory_sync_status") != "ثبت‌شده":
                raise PurchaseValidationError("همگام‌سازی موجودی این فاکتور کامل نیست؛ ابتدا همگام‌سازی را تکمیل کنید.")
        # Validate the proposed version before touching stock or audit state.
        self._snapshot_header(payload, actor_user_id=actor_user_id)
        normalized_lines, _calc = self._snapshot_lines(payload.get("lines") or ())
        if not normalized_lines:
            raise PurchaseValidationError("فاکتور خرید باید دست‌کم یک ردیف کالا داشته باشد.")

        revision_id = pending_revision["revision_id"] if resuming else _id()
        if not resuming:
            old_snapshot = {
                "header": {key: existing.get(key) for key in (
                    "document_no", "jalali_date", "gregorian_date", "supplier_party_id", "supplier_name_snapshot",
                    "warehouse_id", "warehouse_name_snapshot", "base_currency", "gross_minor", "line_discount_minor",
                    "document_discount_minor", "freight_minor", "vat_amount_minor", "final_amount_minor", "notes", "status")},
                "lines": existing.get("lines", []), "transport_costs": existing.get("transport_costs", []),
                "reason": reason, "revision_id": revision_id,
            }
            if self.inventory_service is not None:
                try:
                    self.inventory_service.cancel_purchase_stock(
                        str(invoice_id), str(actor_user_id), reason, revision_id,
                    )
                except Exception as exc:
                    raise PurchaseValidationError(str(exc))
            now = _now()
            with self.database.transaction() as conn:
                row = conn.execute("SELECT status,document_no FROM purchase_invoices WHERE id=?", (str(invoice_id),)).fetchone()
                if not row or row["status"] != "تأییدشده":
                    raise PurchaseValidationError("وضعیت فاکتور تغییر کرده است؛ فهرست را تازه‌سازی کنید.")
                self._audit(conn, "خرید", invoice_id, actor_user_id, "ویرایش نسخه قطعی - سابقه پیش از اصلاح",
                            old_snapshot, now)
                conn.execute("INSERT INTO purchase_revision_guard(invoice_id,revision_id,actor_user_id,created_at) VALUES(?,?,?,?)",
                             (str(invoice_id), revision_id, str(actor_user_id), now))
                conn.execute("UPDATE purchase_invoices SET status='پیش‌نویس',inventory_sync_status='بدون نیاز',updated_at=?,updated_by_user_id=? WHERE id=?",
                             (now, str(actor_user_id), str(invoice_id)))
                conn.execute("DELETE FROM purchase_revision_guard WHERE invoice_id=?", (str(invoice_id),))
        else:
            # The prior audit snapshot is written only after inventory reversal
            # completed.  Do not invoke the reversal again on a recovery attempt.
            current = self.database.connection.execute(
                "SELECT status FROM purchase_invoices WHERE id=?", (str(invoice_id),)
            ).fetchone()
            if not current or current["status"] != "پیش‌نویس":
                raise PurchaseValidationError("وضعیت فاکتور در زمان ادامهٔ اصلاح تغییر کرده است؛ فهرست را تازه‌سازی کنید.")

        updated = self.update_draft(invoice_id, payload, actor_user_id)
        with self.database.transaction() as conn:
            self._audit(conn, "خرید", invoice_id, actor_user_id, "اعمال نسخه جدید فاکتور قطعی",
                        {"revision_id": revision_id, "reason": reason,
                         "previous_document_no": existing.get("document_no"),
                         "new_line_count": len(updated.get("lines", [])),
                         "resumed": bool(resuming)}, _now())
        try:
            return self.confirm_invoice(invoice_id, actor_user_id)
        except Exception as exc:
            draft = self.get_invoice(invoice_id)
            if draft is None or draft.get("status") != "پیش‌نویس":
                raise PurchaseValidationError("اصلاح انجام شد، اما وضعیت نهایی فاکتور نیازمند بررسی است: {}".format(exc))
            draft["revision_warning"] = str(exc)
            with self.database.transaction() as conn:
                self._audit(conn, "خرید", invoice_id, actor_user_id,
                            "نسخه اصلاحی به‌صورت پیش‌نویس باقی ماند",
                            {"revision_id": revision_id, "reason": reason, "error": str(exc)}, _now())
            return draft

    @staticmethod
    def _insert_lines(conn, invoice_id, lines):
        for line in lines:
            conn.execute("""INSERT INTO purchase_invoice_lines(
                id,invoice_id,line_no,product_id,product_code_snapshot,product_name_snapshot,
                purchase_unit_id,purchase_unit_name_snapshot,conversion_mode,factor_to_base_snapshot,
                purchase_quantity,base_unit_id,base_unit_name_snapshot,base_quantity,
                purchase_weight_value_snapshot,purchase_weight_unit_id,purchase_weight_unit_name_snapshot,price_basis_mode,
                package_id_snapshot,package_name_snapshot,package_type_name_snapshot,package_content_quantity_snapshot,
                package_content_unit_name_snapshot,package_base_quantity_per_package_snapshot,
                cargo_mark,unit_price_minor,gross_minor,line_discount_minor,document_discount_allocated_minor,net_tax_basis_minor,
                tax_category,vat_rate_snapshot,vat_amount_minor,input_credit_eligible,notes
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (line["id"], invoice_id, line["line_no"], line["product_id"], line["product_code_snapshot"],
                 line["product_name_snapshot"], line["purchase_unit_id"], line["purchase_unit_name_snapshot"],
                 line["conversion_mode"], line["factor_to_base_snapshot"], line["purchase_quantity"],
                 line["base_unit_id"], line["base_unit_name_snapshot"], line["base_quantity"],
                 line.get("purchase_weight_value_snapshot", ""), line.get("purchase_weight_unit_id", ""),
                 line.get("purchase_weight_unit_name_snapshot", ""),
                 line.get("price_basis_mode", "وزن"),
                 line.get("package_id_snapshot", ""), line.get("package_name_snapshot", ""),
                 line.get("package_type_name_snapshot", ""), line.get("package_content_quantity_snapshot", ""),
                 line.get("package_content_unit_name_snapshot", ""), line.get("package_base_quantity_per_package_snapshot", ""),
                 line.get("cargo_mark", ""),
                 line["unit_price_minor"], line["gross_minor"], line["line_discount_minor"],
                 line["document_discount_allocated_minor"], line["net_tax_basis_minor"], line["tax_category"],
                 line["vat_rate_snapshot"], line["vat_amount_minor"], 1 if line["input_credit_eligible"] else 0,
                 line["notes"]))

    def _audit(self, conn, doc_type, doc_id, actor, event, details, now=None):
        conn.execute("INSERT INTO purchase_audit(id,document_type,document_id,occurred_at,actor_user_id,event_type,details_json) VALUES(?,?,?,?,?,?,?)",
                     (_id(), doc_type, str(doc_id), now or _now(), str(actor or ""), str(event),
                      json.dumps(details or {}, ensure_ascii=False)))

    @guard_document('purchase_invoices', 'invoice_id', PurchaseValidationError)
    def confirm_invoice(self, invoice_id, actor_user_id):
        now = _now()
        with self.database.transaction() as conn:
            invoice = conn.execute("SELECT * FROM purchase_invoices WHERE id=?", (str(invoice_id),)).fetchone()
            if not invoice:
                raise PurchaseValidationError("فاکتور خرید پیدا نشد.")
            if invoice["status"] != "پیش‌نویس":
                raise PurchaseValidationError("فقط پیش‌نویس خرید قابل قطعی‌سازی است.")
            lines = conn.execute("SELECT * FROM purchase_invoice_lines WHERE invoice_id=? AND line_no>0 ORDER BY line_no", (str(invoice_id),)).fetchall()
            if not lines:
                raise PurchaseValidationError("فاکتور خرید ردیف ندارد.")
            unconvertible = [line for line in lines if Decimal(str(line["base_quantity"] or "0")) <= 0]
            if unconvertible:
                raise PurchaseValidationError(
                    "یک یا چند ردیف هنوز مقدار معتبر به واحد پایه ندارند. برای واحد با ضریب ثابت، ضریب را در مدیریت کالا تعریف کنید؛ برای واحد با ضریب متغیر، مقدار واقعی به واحد پایه را در همان ردیف فاکتور وارد کنید. وزن واقعی فاکتور ورودی جداگانه‌ای است و جای مقدار موجودی به واحد پایه را نمی‌گیرد."
                )
            conn.execute("UPDATE purchase_invoices SET status='تأییدشده',inventory_sync_status='در انتظار ثبت',confirmed_at=?,confirmed_by_user_id=?,updated_at=?,updated_by_user_id=? WHERE id=?",
                         (now, str(actor_user_id), now, str(actor_user_id), str(invoice_id)))
            # Capitalize only the shop-borne share of inbound freight. Allocate
            # integer minor units proportionally to each line's net inventory
            # basis and distribute rounding remainders deterministically.
            transport_rows = conn.execute(
                "SELECT shop_share_amount FROM purchase_transport_costs WHERE invoice_id=?",
                (str(invoice_id),),
            ).fetchall()
            shop_freight = sum(int(item[0] or 0) for item in transport_rows)
            freight_allocations = allocate_shop_freight(lines, shop_freight)
            for line_index, line in enumerate(lines):
                payload = {
                    "purchase_id": str(invoice_id), "purchase_no": invoice["document_no"],
                    "purchase_date": str(invoice["gregorian_date"] or ""),
                    "purchase_created_at": str(invoice["created_at"] or now),
                    "line": {"id": line["id"], "product_id": line["product_id"],
                             "product_code": line["product_code_snapshot"], "product_name": line["product_name_snapshot"],
                             "cargo_mark": line["cargo_mark"],
                             "base_unit_id": line["base_unit_id"], "base_unit_name": line["base_unit_name_snapshot"],
                             "base_quantity": line["base_quantity"],
                             "net_tax_basis_minor": int(line["net_tax_basis_minor"] or 0),
                             "capitalized_freight_minor": int(freight_allocations[line_index])},
                    "supplier_party_id": invoice["supplier_party_id"],
                    "supplier_name": invoice["supplier_name_snapshot"],
                    "warehouse_id": invoice["warehouse_id"], "warehouse_name": invoice["warehouse_name_snapshot"],
                    "actor_user_id": str(actor_user_id),
                }
                conn.execute("INSERT INTO purchase_outbox(id,event_type,reference_id,reference_line_id,payload_json,status,created_at) VALUES(?,?,?,?,?,'در انتظار',?)",
                             (_id(), "ورود خرید", str(invoice_id), line["id"], json.dumps(payload, ensure_ascii=False), now))
            self._audit(conn, "خرید", invoice_id, actor_user_id, "قطعی‌سازی", {"document_no": invoice["document_no"]}, now)
        self.sync_pending_inventory(actor_user_id=actor_user_id)
        return self.get_invoice(invoice_id)

    @guard_document('purchase_invoices', 'invoice_id', PurchaseValidationError)
    def delete_unpaid_invoice(self, invoice_id, actor_user_id, reason="حذف فاکتور بدون پرداخت بنا به درخواست کاربر",
                              allow_settled_chain_purge=False):
        """Remove an unpaid purchase from active lists with guarded stock/GL reversals."""
        reason = normalize_persian_display(reason or "").strip()
        if len(reason) < 5:
            raise PurchaseValidationError("علت حذف فاکتور باید حداقل پنج نویسه باشد.")
        if allow_settled_chain_purge:
            checker = getattr(self.accounting_service, "is_system_owner", None)
            if not callable(checker) or not checker(str(actor_user_id or "")):
                raise PurchaseValidationError("حذف فاکتور دارای پرداخت یا دریافت فقط از مسیر حذف زنجیره‌ای مدیر اصلی مجاز است.")
        invoice = self.get_invoice(invoice_id)
        if not invoice or invoice.get("is_deleted"):
            raise PurchaseValidationError("فاکتور پیدا نشد یا قبلاً از فهرست فعال خارج شده است.")
        if invoice.get("status") == "پیش‌نویس":
            return self.delete_draft(invoice_id, actor_user_id)
        if invoice.get("status") != "تأییدشده":
            raise PurchaseValidationError("فقط فاکتور پیش‌نویس یا فاکتور قطعیِ بدون پرداخت قابل حذف است.")
        if self.accounting_service is None:
            raise PurchaseValidationError("سرویس دفترکل برای بررسی پرداخت و برگشت اسناد آماده نیست؛ حذف متوقف شد.")
        if self.database.connection.execute(
                "SELECT 1 FROM purchase_returns WHERE purchase_invoice_id=? LIMIT 1", (str(invoice_id),)).fetchone():
            raise PurchaseValidationError("برای این فاکتور برگشت خرید ثبت شده است؛ ابتدا سند برگشت را تعیین تکلیف کنید.")
        lines = list(invoice.get("lines") or ())
        line_ids = [str(line.get("id") or "") for line in lines if line.get("id")]
        line_id_set = set(line_ids)
        outbox_rows = [dict(row) for row in self.database.connection.execute(
            "SELECT * FROM purchase_outbox WHERE reference_id=? ORDER BY created_at,id", (str(invoice_id),)).fetchall()]
        if not outbox_rows:
            raise PurchaseValidationError("رویدادهای ورود موجودی این فاکتور پیدا نشد؛ برای جلوگیری از مغایرت حذف متوقف شد.")
        inv_conn = self.inventory_service.database.connection if self.inventory_service is not None else None
        if inv_conn is None:
            raise PurchaseValidationError("دفتر انبار برای حذف ایمن فاکتور در دسترس نیست.")
        all_sources = [dict(row) for row in inv_conn.execute(
            "SELECT * FROM inventory_sources WHERE source_type='خرید' AND source_document_id=?",
            (str(invoice_id),)).fetchall()]
        active_sources = [source for source in all_sources if str(source.get("source_status") or "") == "فعال"]
        by_line = {str(source.get("source_line_id") or ""): source for source in active_sources}
        current_outbox = [row for row in outbox_rows if str(row.get("reference_line_id") or "") in line_id_set]
        registered_current = [row for row in current_outbox if str(row.get("status") or "") == "ثبت‌شده"]
        if registered_current and not active_sources:
            prior_markers = inv_conn.execute(
                "SELECT 1 FROM inventory_external_events WHERE external_event_id LIKE ? LIMIT 1",
                ("purchase-revision:delete-unpaid:" + str(invoice_id) + ":%",),
            ).fetchone()
            if not prior_markers:
                raise PurchaseValidationError("فاکتور در صف خرید ثبت‌شده است اما منبع فعال متناظر پیدا نشد؛ ابتدا مغایرت دفتر انبار را بررسی کنید.")
        for source in active_sources:
            events = inv_conn.execute(
                "SELECT event_type FROM inventory_ledger WHERE source_id=? ORDER BY occurred_at,id",
                (str(source.get("id") or ""),),
            ).fetchall()
            if any(str(event["event_type"] or "") != "ورود از خرید" for event in events):
                raise PurchaseValidationError(
                    "کالای یکی از ردیف‌های این فاکتور در عملیات بعدی استفاده شده است؛ حذف کامل امن نیست. ابتدا اسناد وابسته را تعیین تکلیف کنید.")
        # Pending purchase outbox entries can be canceled only when their physical source
        # has not been created. A partially registered receipt is handled by the stock
        # cancellation service, which searches all sources by this invoice ID.
        for event in outbox_rows:
            if str(event.get("status") or "") == "ثبت‌شده" and str(event.get("reference_line_id") or "") in line_id_set:
                line = next((item for item in lines if str(item.get("id") or "") == str(event.get("reference_line_id") or "")), None)
                source_id = str((line or {}).get("inventory_source_id") or "")
                if source_id:
                    source = next((item for item in all_sources if str(item.get("id") or "") == source_id), None)
                    if source and str(source.get("source_status") or "") not in ("فعال", "باطل‌شده"):
                        raise PurchaseValidationError("وضعیت منبع موجودی این خرید نامشخص است؛ حذف متوقف شد.")
        line_event_keys = []
        for line_id in line_ids:
            line_event_keys.extend(["purchase:" + line_id, "purchase:" + line_id + ":layer:%"])
        check = self.accounting_service.check_invoice_removal(
            "purchase_invoice", str(invoice_id), valuation_event_keys=line_event_keys, related_line_ids=line_ids,
            allow_settled_chain_purge=allow_settled_chain_purge, actor_user_id=actor_user_id)
        if not check.get("allowed"):
            raise PurchaseValidationError(check.get("reason") or "حذف فاکتور از نظر پرداخت یا دفترکل مجاز نیست.")
        # Reverse untouched physical receipts first. The operation has deterministic
        # markers; repeating it after an interrupted cross-database workflow is safe.
        self.inventory_service.cancel_purchase_stock(
            str(invoice_id), str(actor_user_id), reason, "delete-unpaid:" + str(invoice_id))
        self.accounting_service.reverse_unpaid_invoice_journals(
            "purchase_invoice", str(invoice_id), invoice.get("document_no") or "", line_event_keys,
            line_ids, str(actor_user_id), reason, allow_settled_chain_purge=allow_settled_chain_purge)
        now = _now()
        with self.database.transaction() as conn:
            current = conn.execute(
                "SELECT status,is_deleted,document_no FROM purchase_invoices WHERE id=?", (str(invoice_id),)).fetchone()
            if not current or current["is_deleted"]:
                raise PurchaseValidationError("فاکتور هم‌زمان حذف شده یا دیگر در دسترس نیست؛ فهرست را تازه‌سازی کنید.")
            if current["status"] != "تأییدشده":
                raise PurchaseValidationError("وضعیت فاکتور در حین حذف تغییر کرده است؛ فهرست را تازه‌سازی کنید.")
            conn.execute("INSERT OR REPLACE INTO purchase_revision_guard(invoice_id,revision_id,actor_user_id,created_at) VALUES(?,?,?,?)",
                         (str(invoice_id), "delete-unpaid:" + str(invoice_id), str(actor_user_id), now))
            conn.execute("""UPDATE purchase_invoices SET status='لغوشده',is_deleted=1,deleted_at=?,deleted_by_user_id=?,
                cancelled_at=?,cancelled_by_user_id=?,cancellation_reason=?,inventory_sync_status='بدون نیاز',
                updated_at=?,updated_by_user_id=? WHERE id=?""",
                (now, str(actor_user_id), now, str(actor_user_id), reason, now, str(actor_user_id), str(invoice_id)))
            conn.execute("DELETE FROM purchase_revision_guard WHERE invoice_id=?", (str(invoice_id),))
            conn.execute("""UPDATE purchase_outbox SET status='لغوشده با حذف فاکتور',last_error=?,processed_at=COALESCE(processed_at,?)
                WHERE reference_id=? AND status<>'ثبت‌شده'""",
                ("لغو شد؛ فاکتور خرید بدون پرداخت حذف شده است.", now, str(invoice_id)))
            self._audit(conn, "فاکتور خرید", invoice_id, actor_user_id, "حذف فاکتور بدون پرداخت",
                        {"document_no": current["document_no"], "reason": reason, "soft_delete": True,
                         "reversed_inventory_sources": [str(row.get("id") or "") for row in active_sources],
                         "cancelled_pending_events": [str(row.get("id") or "") for row in outbox_rows if str(row.get("status") or "") != "ثبت‌شده"]}, now)
        result = self.get_invoice(invoice_id)
        if result is not None:
            result["removed_from_active_list"] = True
        return result or True

    @guard_document('purchase_invoices', 'invoice_id', PurchaseValidationError)
    def delete_draft(self, invoice_id, actor_user_id):
        """Soft-delete only an unposted purchase draft; preserve audit history."""
        now = _now()
        with self.database.transaction() as conn:
            row = conn.execute("SELECT status,is_deleted,document_no FROM purchase_invoices WHERE id=?", (str(invoice_id),)).fetchone()
            if not row or row["is_deleted"]:
                raise PurchaseValidationError("پیش‌نویس فاکتور پیدا نشد یا قبلاً حذف شده است.")
            if row["status"] != "پیش‌نویس":
                raise PurchaseValidationError("فاکتور قطعی قابل حذف نیست؛ برای اصلاح آن باید از فرایند ابطال استفاده شود.")
            conn.execute("UPDATE purchase_invoices SET is_deleted=1,deleted_at=?,deleted_by_user_id=?,updated_at=?,updated_by_user_id=? WHERE id=?",
                         (now, str(actor_user_id), now, str(actor_user_id), str(invoice_id)))
            self._audit(conn, "فاکتور خرید", invoice_id, actor_user_id, "حذف پیش‌نویس", {"document_no": row["document_no"], "soft_delete": True}, now)
        return True

    @guard_document('purchase_invoices', 'invoice_id', PurchaseValidationError)
    def cancel_draft(self, invoice_id, actor_user_id, reason):
        reason = normalize_persian_display(reason or "").strip()
        if len(reason) < 5:
            raise PurchaseValidationError("علت لغو پیش‌نویس باید حداقل پنج نویسه باشد.")
        now = _now()
        with self.database.transaction() as conn:
            row = conn.execute("SELECT * FROM purchase_invoices WHERE id=?", (str(invoice_id),)).fetchone()
            if not row or row["status"] != "پیش‌نویس":
                raise PurchaseValidationError("فقط پیش‌نویس قابل لغو است؛ خرید قطعی با حذف یا لغو ساده اصلاح نمی‌شود.")
            conn.execute("UPDATE purchase_invoices SET status='لغوشده',cancelled_at=?,cancelled_by_user_id=?,cancellation_reason=?,updated_at=?,updated_by_user_id=? WHERE id=?",
                         (now, str(actor_user_id), reason, now, str(actor_user_id), str(invoice_id)))
            self._audit(conn, "خرید", invoice_id, actor_user_id, "لغو پیش‌نویس", {"reason": reason}, now)
        return self.get_invoice(invoice_id)

    def _sync_event(self, event, actor_user_id=None):
        payload = json.loads(event["payload_json"])
        if event["event_type"] == "ورود خرید":
            source_id = self.inventory_service.register_purchase_source(
                payload["purchase_id"], payload["purchase_no"], payload["line"],
                payload["supplier_party_id"], payload["supplier_name"],
                payload["warehouse_id"], payload["warehouse_name"],
                actor_user_id or payload.get("actor_user_id", "system"),
                purchase_date=payload.get("purchase_date", ""),
                purchase_created_at=payload.get("purchase_created_at", ""))
            with self.database.transaction() as conn:
                conn.execute("UPDATE purchase_invoice_lines SET inventory_source_id=? WHERE id=?",
                             (source_id, event["reference_line_id"]))
        else:
            self.inventory_service.return_purchase_quantity(
                payload["source_id"], payload["warehouse_id"], payload["warehouse_name"],
                payload["base_quantity"], payload["return_no"],
                actor_user_id or payload.get("actor_user_id", "system"), payload["reason"],
                idempotency_key=event["id"],
                return_date=payload.get("return_date", ""),
                return_created_at=payload.get("return_created_at", ""),
                return_credit_minor=payload.get("return_credit_minor", 0))
        with self.database.transaction() as conn:
            conn.execute("UPDATE purchase_outbox SET status='ثبت‌شده',attempts=attempts+1,last_error='',processed_at=? WHERE id=?",
                         (_now(), event["id"]))
            self._refresh_sync_status(conn, event["reference_id"], event["event_type"])

    def _refresh_sync_status(self, conn, reference_id, event_type=None):
        pending = conn.execute("SELECT COUNT(*) FROM purchase_outbox WHERE reference_id=? AND status NOT IN ('ثبت‌شده','لغوشده با حذف فاکتور')",
                               (str(reference_id),)).fetchone()[0]
        if event_type == "برگشت خرید" or conn.execute("SELECT 1 FROM purchase_returns WHERE id=?", (str(reference_id),)).fetchone():
            conn.execute("UPDATE purchase_returns SET inventory_sync_status=? WHERE id=?",
                         ("ثبت‌شده" if pending == 0 else "در انتظار ثبت", str(reference_id)))
        else:
            conn.execute("UPDATE purchase_invoices SET inventory_sync_status=? WHERE id=?",
                         ("ثبت‌شده" if pending == 0 else "در انتظار ثبت", str(reference_id)))

    def sync_pending_inventory(self, actor_user_id="system"):
        events = self.database.connection.execute("SELECT * FROM purchase_outbox WHERE status NOT IN ('ثبت‌شده','لغوشده با حذف فاکتور') ORDER BY created_at,id").fetchall()
        processed, failed = 0, []
        for event in events:
            try:
                self._sync_event(event, actor_user_id)
                processed += 1
            except Exception as exc:
                message = normalize_persian_display(str(exc))[:500]
                with self.database.transaction() as conn:
                    conn.execute("UPDATE purchase_outbox SET attempts=attempts+1,last_error=? WHERE id=?",
                                 (message, event["id"]))
                    self._refresh_sync_status(conn, event["reference_id"], event["event_type"])
                failed.append({"event_id": event["id"], "error": message})
        return {"processed": processed, "failed": failed}

    def create_return(self, invoice_id, payload, actor_user_id):
        reason = normalize_persian_display((payload or {}).get("reason") or "").strip()
        if len(reason) < 3:
            raise PurchaseValidationError("علت برگشت از خرید را وارد کنید.")
        invoice = self.get_invoice(invoice_id)
        if not invoice or invoice["status"] != "تأییدشده":
            raise PurchaseValidationError("برگشت فقط از فاکتور خرید قطعی امکان‌پذیر است.")
        # Ensure all invoice lines have stock source IDs before creating a return.
        sync_result = self.sync_pending_inventory(actor_user_id=actor_user_id)
        invoice = self.get_invoice(invoice_id)
        if any(not line.get("inventory_source_id") for line in invoice["lines"]):
            raise PurchaseValidationError("ثبت موجودی خرید هنوز کامل نشده است؛ همگام‌سازی را دوباره اجرا کنید.")
        requested = (payload or {}).get("lines") or ()
        if not requested:
            raise PurchaseValidationError("حداقل یک ردیف برای برگشت انتخاب کنید.")
        return_lines = []
        requested_by_line = {}
        net_total = vat_total = supplier_total = credit_reversal = 0
        for item in requested:
            line_id = str(item.get("purchase_line_id") or "")
            original = next((line for line in invoice["lines"] if line["id"] == line_id), None)
            if not original:
                raise PurchaseValidationError("یکی از ردیف‌های برگشت متعلق به فاکتور اصلی نیست.")
            qty = _decimal(item.get("returned_quantity"), "مقدار برگشتی", positive=True)
            prior = self._prior_returned_quantity(line_id) + requested_by_line.get(line_id, Decimal("0"))
            calc_original = {
                "quantity": original["purchase_quantity"],
                "net_tax_basis_minor": original["net_tax_basis_minor"],
                "vat_amount_minor": original["vat_amount_minor"],
                "tax_category": original["tax_category"],
                "input_credit_eligible": bool(original["input_credit_eligible"]),
            }
            amounts = calculate_purchase_return(calc_original, qty, prior)
            requested_by_line[line_id] = requested_by_line.get(line_id, Decimal("0")) + qty
            ratio = qty / Decimal(original["purchase_quantity"])
            base_qty = Decimal(original["base_quantity"]) * ratio
            source_balances = self.inventory_service.get_source_balances(
                original["inventory_source_id"], "قابل برداشت")
            available = sum((item["balance"] for item in source_balances), Decimal("0"))
            already_requested = sum((Decimal(item["base_quantity"]) for item in return_lines
                                     if item["source_id"] == original["inventory_source_id"]), Decimal("0"))
            if already_requested + base_qty > available:
                raise PurchaseValidationError(
                    "موجودی قابل برداشت این ردیف در همه انبارها برای برگشت کافی نیست؛ مقدار برگشتی را بررسی کنید.")
            remaining_to_allocate = base_qty
            allocations = []
            for balance in source_balances:
                if remaining_to_allocate <= 0:
                    break
                take = min(remaining_to_allocate, balance["balance"])
                if take > 0:
                    allocations.append({"warehouse_id": balance["warehouse_id"],
                                       "warehouse_name": balance["warehouse_name"],
                                       "base_quantity": str(take)})
                    remaining_to_allocate -= take
            if remaining_to_allocate > 0:
                raise PurchaseValidationError("موجودی انبار هنگام ثبت برگشت تغییر کرده است؛ دوباره تلاش کنید.")
            return_lines.append({
                "id": _id(), "purchase_line_id": line_id, "product_id": original["product_id"],
                "product_name_snapshot": original["product_name_snapshot"],
                "returned_quantity": str(qty),
                "purchase_unit_name_snapshot": original["purchase_unit_name_snapshot"],
                "base_quantity": str(base_qty),
                "base_unit_name_snapshot": original["base_unit_name_snapshot"],
                "returned_weight_value_snapshot": (
                    str(Decimal(original.get("purchase_weight_value_snapshot") or original["base_quantity"]) * ratio)
                    if original.get("purchase_weight_unit_name_snapshot") or original.get("base_unit_dimension_snapshot") == "وزن"
                    else ""),
                "weight_unit_name_snapshot": (original.get("purchase_weight_unit_name_snapshot") or original.get("base_unit_name_snapshot", "")),
                "net_credit_minor": amounts["net_credit_minor"], "vat_credit_minor": amounts["vat_credit_minor"],
                "supplier_credit_minor": amounts["supplier_credit_minor"],
                "input_credit_reversal_minor": amounts["input_credit_reversal_minor"],
                "source_id": original["inventory_source_id"], "allocations": allocations,
            })
            net_total += amounts["net_credit_minor"]
            vat_total += amounts["vat_credit_minor"]
            supplier_total += amounts["supplier_credit_minor"]
            credit_reversal += amounts["input_credit_reversal_minor"]
        return_date = datetime.now().astimezone().date()
        jy, jm, jd = gregorian_to_jalali_parts(return_date)
        return_jalali_date = "{:04d}/{:02d}/{:02d}".format(jy, jm, jd)
        return_no = self.numbering_service.next_number("purchase_return", on_date=return_date)
        return_id, now = _id(), _now()
        with self.database.transaction() as conn:
            conn.execute("""INSERT INTO purchase_returns(
                id,document_no,jalali_date,gregorian_date,purchase_invoice_id,purchase_document_no_snapshot,supplier_party_id,
                supplier_name_snapshot,warehouse_id,warehouse_name_snapshot,base_currency,status,
                net_credit_minor,vat_credit_minor,supplier_credit_minor,reason,inventory_sync_status,
                created_at,created_by_user_id
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,'تأییدشده',?,?,?,?,'در انتظار ثبت',?,?)""",
                (return_id, return_no, return_jalali_date, return_date.isoformat(), invoice["id"],
                 invoice["document_no"], invoice["supplier_party_id"], invoice["supplier_name_snapshot"],
                 invoice["warehouse_id"], invoice["warehouse_name_snapshot"], invoice["base_currency"],
                 net_total, vat_total, supplier_total, reason, now, str(actor_user_id)))
            for line in return_lines:
                conn.execute("""INSERT INTO purchase_return_lines(
                    id,return_id,purchase_line_id,product_id,product_name_snapshot,returned_quantity,
                    purchase_unit_name_snapshot,base_quantity,base_unit_name_snapshot,net_credit_minor,vat_credit_minor,
                    supplier_credit_minor,input_credit_reversal_minor,returned_weight_value_snapshot,weight_unit_name_snapshot
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (line["id"], return_id, line["purchase_line_id"], line["product_id"],
                     line["product_name_snapshot"], line["returned_quantity"], line["purchase_unit_name_snapshot"],
                     line["base_quantity"], line["base_unit_name_snapshot"], line["net_credit_minor"],
                     line["vat_credit_minor"], line["supplier_credit_minor"], line["input_credit_reversal_minor"],
                     line.get("returned_weight_value_snapshot", ""), line.get("weight_unit_name_snapshot", "")))
                credit_remaining = int(line["net_credit_minor"] or 0)
                quantity_remaining = Decimal(str(line["base_quantity"] or "0"))
                for alloc_index, allocation in enumerate(line["allocations"]):
                    alloc_qty = Decimal(str(allocation["base_quantity"] or "0"))
                    if alloc_index == len(line["allocations"]) - 1:
                        allocation_credit = credit_remaining
                    elif quantity_remaining > 0:
                        allocation_credit = int((Decimal(line["net_credit_minor"] or 0) * alloc_qty /
                                                 Decimal(str(line["base_quantity"] or "1"))).quantize(Decimal("1")))
                        allocation_credit = min(credit_remaining, max(0, allocation_credit))
                    else:
                        allocation_credit = 0
                    credit_remaining -= allocation_credit
                    quantity_remaining -= alloc_qty
                    event_payload = {
                        "source_id": line["source_id"], "warehouse_id": allocation["warehouse_id"],
                        "warehouse_name": allocation["warehouse_name"], "base_quantity": allocation["base_quantity"],
                        "return_credit_minor": allocation_credit,
                        "return_no": return_no, "return_date": return_date.isoformat(),
                        "return_created_at": now, "reason": reason, "actor_user_id": str(actor_user_id),
                    }
                    conn.execute("INSERT INTO purchase_outbox(id,event_type,reference_id,reference_line_id,payload_json,status,created_at) VALUES(?,?,?,?,?,'در انتظار',?)",
                                 (_id(), "برگشت خرید", return_id, line["id"], json.dumps(event_payload, ensure_ascii=False), now))
            self._audit(conn, "برگشت خرید", return_id, actor_user_id, "ثبت برگشت", {
                "return_no": return_no, "purchase_no": invoice["document_no"], "reason": reason,
                "net_credit_minor": net_total, "vat_credit_minor": vat_total,
                "input_credit_reversal_minor": credit_reversal,
            }, now)
        self.sync_pending_inventory(actor_user_id=actor_user_id)
        return self.get_return(return_id)

    def _prior_returned_quantity(self, purchase_line_id):
        rows = self.database.connection.execute("""SELECT rl.returned_quantity FROM purchase_return_lines rl
            JOIN purchase_returns r ON r.id=rl.return_id WHERE rl.purchase_line_id=? AND r.status='تأییدشده'""",
            (str(purchase_line_id),)).fetchall()
        return sum((Decimal(row[0]) for row in rows), Decimal("0"))

    def get_pending_confirmed_revision(self, invoice_id):
        """Return the last uncompleted confirmed-invoice revision for a draft.

        The stock reversal and the immutable "prior snapshot" audit event are
        committed before the draft rewrite.  A process interruption after that
        point must be resumable without reversing inventory or commissions twice.
        """
        invoice = self.database.connection.execute(
            "SELECT status FROM purchase_invoices WHERE id=?",
            (str(invoice_id),),
        ).fetchone()
        if not invoice or invoice["status"] != "پیش‌نویس":
            return None
        row = self.database.connection.execute(
            "SELECT event_type,details_json,occurred_at FROM purchase_audit "
            "WHERE document_type=? AND document_id=? "
            "AND event_type='ویرایش نسخه قطعی - سابقه پیش از اصلاح' "
            "ORDER BY rowid DESC LIMIT 1",
            ("خرید", str(invoice_id)),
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
        row = self.database.connection.execute("SELECT * FROM purchase_invoices WHERE id=?", (str(invoice_id),)).fetchone()
        if not row:
            return None
        item = dict(row)
        item["lines"] = [dict(r) for r in self.database.connection.execute(
            "SELECT * FROM purchase_invoice_lines WHERE invoice_id=? AND line_no>0 ORDER BY line_no", (str(invoice_id),)).fetchall()]
        for line in item["lines"]:
            base_unit = self.catalog_service.get_unit(line.get("base_unit_id")) if line.get("base_unit_id") else None
            line["base_unit_dimension_snapshot"] = (base_unit or {}).get("dimension", "")
            if line["base_unit_dimension_snapshot"] == "وزن" and not line.get("purchase_weight_value_snapshot"):
                line["purchase_weight_value_snapshot"] = line.get("base_quantity", "")
                line["purchase_weight_unit_name_snapshot"] = line.get("base_unit_name_snapshot", "")
                line["purchase_weight_unit_id"] = line.get("base_unit_id", "")
        item["transport_costs"] = [dict(r) for r in self.database.connection.execute(
            "SELECT * FROM purchase_transport_costs WHERE invoice_id=? "
            "ORDER BY CASE leg_code WHEN 'depot_to_warehouse' THEN 0 WHEN 'to_depot' THEN 1 ELSE 99 END",
            (str(invoice_id),)).fetchall()]
        item["returns"] = [dict(r) for r in self.database.connection.execute(
            "SELECT * FROM purchase_returns WHERE purchase_invoice_id=? ORDER BY gregorian_date DESC,created_at DESC,document_no DESC", (str(invoice_id),)).fetchall()]
        return item

    def get_returnable_lines(self, invoice_id):
        invoice = self.get_invoice(invoice_id)
        if not invoice:
            return []
        result = []
        for line in invoice["lines"]:
            prior = self._prior_returned_quantity(line["id"])
            original_qty = Decimal(line["purchase_quantity"])
            remaining = max(Decimal("0"), original_qty - prior)
            balances = self.inventory_service.get_source_balances(
                line.get("inventory_source_id") or "", "قابل برداشت") if line.get("inventory_source_id") else []
            available_base = sum((item["balance"] for item in balances), Decimal("0"))
            ratio = Decimal(line["base_quantity"]) / original_qty if original_qty else Decimal("0")
            by_stock = available_base / ratio if ratio else Decimal("0")
            line_copy = dict(line)
            line_copy["returned_quantity_before"] = str(prior)
            line_copy["remaining_returnable_quantity"] = str(min(remaining, by_stock))
            result.append(line_copy)
        return result

    def get_return(self, return_id):
        row = self.database.connection.execute("SELECT * FROM purchase_returns WHERE id=?", (str(return_id),)).fetchone()
        if not row:
            return None
        item = dict(row)
        item["lines"] = [dict(r) for r in self.database.connection.execute(
            "SELECT * FROM purchase_return_lines WHERE return_id=?", (str(return_id),)).fetchall()]
        for line in item["lines"]:
            original = self.database.connection.execute(
                "SELECT base_unit_id FROM purchase_invoice_lines WHERE id=?",
                (str(line.get("purchase_line_id") or ""),),
            ).fetchone()
            base_unit = self.catalog_service.get_unit(original["base_unit_id"]) if original and original["base_unit_id"] else None
            line["base_unit_dimension_snapshot"] = (base_unit or {}).get("dimension", "")
        for line in item["lines"]:
            if not line.get("returned_weight_value_snapshot"):
                line["returned_weight_value_snapshot"] = line.get("base_quantity", "")
                line["weight_unit_name_snapshot"] = line.get("base_unit_name_snapshot", "")
        return item

    def list_invoices(self, search="", status="همه", supplier_party_id="", limit=None, offset=0):
        """List purchase invoices with SQL-side search and optional paging.

        Full results remain the default for reports and other existing service
        consumers. The interactive register can request bounded pages.
        """
        clauses, args = [], []
        if status == "حذف‌شده":
            clauses.append("purchase_invoices.is_deleted=1")
        else:
            clauses.append("purchase_invoices.is_deleted=0")
            if status in ("پیش‌نویس", "تأییدشده", "لغوشده"):
                clauses.append("purchase_invoices.status=?")
                args.append(status)
        if supplier_party_id:
            clauses.append("purchase_invoices.supplier_party_id=?")
            args.append(str(supplier_party_id))
        search_text = str(search or "").strip()
        if search_text:
            clauses.append("""rasme_search_matches(
                ?,purchase_invoices.document_no,purchase_invoices.supplier_name_snapshot,
                purchase_invoices.warehouse_name_snapshot,purchase_invoices.notes,
                purchase_invoices.jalali_date,purchase_invoices.status,
                COALESCE(line_search.searchable_text,'')
            )=1""")
            args.append(search_text)
            sql = """WITH line_search AS (
                SELECT pil.invoice_id,
                       group_concat(
                           COALESCE(pil.product_name_snapshot,'') || ' ' ||
                           COALESCE(pil.product_code_snapshot,'') || ' ' ||
                           COALESCE(pil.purchase_unit_name_snapshot,'') || ' ' ||
                           COALESCE(pil.base_unit_name_snapshot,''), ' '
                       ) AS searchable_text
                FROM purchase_invoice_lines AS pil
                WHERE pil.line_no>0
                GROUP BY pil.invoice_id
            ) SELECT purchase_invoices.*
              FROM purchase_invoices
              LEFT JOIN line_search ON line_search.invoice_id=purchase_invoices.id"""
        else:
            sql = "SELECT purchase_invoices.* FROM purchase_invoices"
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        sql += where + " ORDER BY purchase_invoices.gregorian_date DESC,"
        sql += "purchase_invoices.created_at DESC,purchase_invoices.document_no DESC"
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
                    "THEN 1 ELSE 0 END) AS pending FROM purchase_outbox WHERE reference_id=? AND event_type='ورود خرید'",
                    (str(item.get("id") or ""),),
                ).fetchone()
                total = int((sync_counts["total"] if sync_counts else 0) or 0)
                pending_count = int((sync_counts["pending"] if sync_counts else 0) or 0)
                if total and pending_count == 0:
                    with self.database.transaction() as conn:
                        conn.execute("UPDATE purchase_invoices SET inventory_sync_status='ثبت‌شده' WHERE id=?",
                                     (str(item["id"]),))
                    item["inventory_sync_status"] = "ثبت‌شده"
                error_row = self.database.connection.execute(
                    "SELECT last_error FROM purchase_outbox WHERE reference_id=? AND event_type='ورود خرید' "
                    "AND status NOT IN ('ثبت‌شده','لغوشده با حذف فاکتور') AND COALESCE(last_error,'')<>'' "
                    "ORDER BY attempts DESC,created_at DESC LIMIT 1", (str(item.get("id") or ""),),
                ).fetchone()
                item["inventory_sync_error"] = str(error_row[0] or "") if error_row else ""
                if not total:
                    if not item["inventory_sync_error"]:
                        item["inventory_sync_error"] = "رویداد ثبت موجودی برای این فاکتور خرید پیدا نشد."
                    item["inventory_sync_status"] = "در انتظار ثبت (نیازمند بررسی)"
        return items

    def list_returns(self, search=""):
        rows = [dict(r) for r in self.database.connection.execute(
            "SELECT * FROM purchase_returns ORDER BY gregorian_date DESC,created_at DESC,document_no DESC").fetchall()]
        for item in rows:
            sync_counts = self.database.connection.execute(
                "SELECT COUNT(*) AS total, SUM(CASE WHEN status NOT IN ('ثبت‌شده','لغوشده با حذف فاکتور') "
                "THEN 1 ELSE 0 END) AS pending FROM purchase_outbox "
                "WHERE reference_id=? AND event_type='برگشت خرید'", (str(item.get("id") or ""),)
            ).fetchone()
            total = int((sync_counts["total"] if sync_counts else 0) or 0)
            pending = int((sync_counts["pending"] if sync_counts else 0) or 0)
            if total and pending == 0 and item.get("inventory_sync_status") != "ثبت‌شده":
                with self.database.transaction() as conn:
                    conn.execute("UPDATE purchase_returns SET inventory_sync_status='ثبت‌شده' WHERE id=?",
                                 (str(item["id"]),))
                item["inventory_sync_status"] = "ثبت‌شده"
            error_row = self.database.connection.execute(
                "SELECT last_error FROM purchase_outbox WHERE reference_id=? AND event_type='برگشت خرید' "
                "AND status NOT IN ('ثبت‌شده','لغوشده با حذف فاکتور') AND COALESCE(last_error,'')<>'' "
                "ORDER BY attempts DESC,created_at DESC LIMIT 1", (str(item.get("id") or ""),)
            ).fetchone()
            item["inventory_sync_error"] = str(error_row[0] or "") if error_row else ""
            if str(item.get("inventory_sync_status") or "") in ("در انتظار ثبت", "در انتظار ثبت (نیازمند بررسی)") and not total:
                if not item["inventory_sync_error"]:
                    item["inventory_sync_error"] = "رویداد ثبت موجودی برای این برگشت خرید پیدا نشد."
                item["inventory_sync_status"] = "در انتظار ثبت (نیازمند بررسی)"
        if str(search or "").strip():
            filtered = []
            for row in rows:
                line_rows = self.database.connection.execute(
                    "SELECT product_name_snapshot,purchase_unit_name_snapshot FROM purchase_return_lines WHERE return_id=?",
                    (str(row["id"]),)).fetchall()
                product_values = []
                for line in line_rows:
                    product_values.extend(tuple(line))
                if search_matches(
                    search, row.get("document_no"), row.get("purchase_document_no_snapshot"),
                    row.get("supplier_name_snapshot"), row.get("warehouse_name_snapshot"),
                    row.get("reason"), row.get("jalali_date"), *product_values,
                ):
                    filtered.append(row)
            rows = filtered
        return rows

    def retry_return_inventory_sync(self, return_id, actor_user_id="system"):
        """Retry inventory-return events for a single purchase return only."""
        events = self.database.connection.execute(
            "SELECT * FROM purchase_outbox WHERE reference_id=? AND event_type='برگشت خرید' "
            "AND status NOT IN ('ثبت‌شده','لغوشده با حذف فاکتور') ORDER BY created_at,id",
            (str(return_id),),
        ).fetchall()
        processed, failed = 0, []
        for event in events:
            try:
                self._sync_event(event, actor_user_id)
                processed += 1
            except Exception as exc:
                message = normalize_persian_display(str(exc))[:500]
                with self.database.transaction() as conn:
                    conn.execute("UPDATE purchase_outbox SET attempts=attempts+1,last_error=? WHERE id=?",
                                 (message, event["id"]))
                    self._refresh_sync_status(conn, str(return_id), "برگشت خرید")
                failed.append({"event_id": event["id"], "error": message})
        return {"processed": processed, "failed": failed}

    def retry_inventory_sync(self, actor_user_id="system"):
        return self.sync_pending_inventory(actor_user_id)

    def close(self):
        self.database.close()
