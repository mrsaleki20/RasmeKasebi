"""دفتر موجودی چندمنبعی رسم کاسبی — مرحله هشتم.

موجودی از دفتر گردش تغییرناپذیر محاسبه می‌شود؛ مانده‌ها قابل ویرایش مستقیم نیستند.
هر ردیف رسید تأییدشده یک منبع مستقل است. انتقال، همان منبع را بین انبارها جابه‌جا می‌کند.
"""
import os
import sqlite3
import uuid
import json
import logging
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from .persian_text import to_standard_digits, normalize_persian_display, search_matches

SCHEMA_VERSION = 10
logger = logging.getLogger(__name__)


class InventoryError(ValueError):
    """خطای قواعد موجودی."""


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _id():
    return str(uuid.uuid4())


def _document_line_order(line):
    """Keep transfer source deduction before destination addition in every view."""
    try:
        details = json.loads(line.get("details_json") or "{}")
    except (TypeError, ValueError):
        details = {}
    operation = details.get("operation")
    if operation == "transfer_out":
        return (0, 0)
    if operation == "transfer_in":
        return (0, 1)
    return (1, int(details.get("posting_index") or 0))


def _qty(value, label="مقدار"):
    raw = to_standard_digits(str(value if value is not None else "")).replace("٬", "").replace(",", "").strip()
    try:
        result = Decimal(raw)
    except (InvalidOperation, TypeError):
        raise InventoryError("{} معتبر نیست.".format(label))
    if not result.is_finite() or result <= 0:
        raise InventoryError("{} باید بزرگ‌تر از صفر باشد.".format(label))
    return result


class _DecimalSum(object):
    """SQLite aggregate that sums decimal text without binary-float rounding."""
    def __init__(self):
        self.total = Decimal("0")

    def step(self, value):
        if value in (None, ""):
            return
        self.total += Decimal(str(value))

    def finalize(self):
        return format(self.total.normalize(), "f")



def _reject_json_constant(value):
    """Reject non-standard NaN/Infinity tokens just like SQLite JSON1."""
    raise ValueError("Invalid JSON constant: {}".format(value))


def _sqlite_json_valid_compat(value):
    """Python fallback for SQLite JSON1 json_valid() on older Windows builds."""
    if value is None:
        return 0
    try:
        json.loads(value, parse_constant=_reject_json_constant)
        return 1
    except (TypeError, ValueError, UnicodeDecodeError):
        return 0


def _sqlite_json_extract_compat(value, path):
    """Small JSON1-compatible extractor for the static paths used by inventory queries."""
    if value is None or path is None:
        return None
    try:
        current = json.loads(value, parse_constant=_reject_json_constant)
    except (TypeError, ValueError, UnicodeDecodeError):
        return None
    path = str(path)
    if path == '$':
        pass
    elif path.startswith('$.'):
        index = 1
        while index < len(path):
            if path[index] == '.':
                index += 1
                start = index
                while index < len(path) and path[index] not in '.[':
                    index += 1
                key = path[start:index]
                if not key or not isinstance(current, dict) or key not in current:
                    return None
                current = current[key]
            elif path[index] == '[':
                close = path.find(']', index + 1)
                if close < 0:
                    return None
                token = path[index + 1:close].strip()
                if not token.isdigit() or not isinstance(current, list):
                    return None
                position = int(token)
                if position >= len(current):
                    return None
                current = current[position]
                index = close + 1
            else:
                return None
    else:
        return None

    if current is None:
        return None
    if isinstance(current, bool):
        return 1 if current else 0
    if isinstance(current, (dict, list)):
        return json.dumps(current, ensure_ascii=False, separators=(',', ':'))
    return current


def _ensure_sqlite_json_compatibility(connection):  # STAGE569_SQLITE_JSON1_COMPATIBILITY
    """Register Python fallbacks only when this SQLite build lacks JSON1 functions.

    Some Windows Python 3.8 distributions ship SQLite 3.35.x without JSON1.
    Inventory's Stage564 query uses json_valid/json_extract, so absence of either
    function used to abort the entire inventory balance query.
    """
    probes = (
        ('json_valid', 1, "SELECT json_valid('{}')", _sqlite_json_valid_compat),
        ('json_extract', 2, "SELECT json_extract('{}','$.probe')", _sqlite_json_extract_compat),
    )
    for name, argument_count, sql, fallback in probes:
        try:
            connection.execute(sql).fetchone()
        except sqlite3.OperationalError as exc:
            if 'no such function' not in str(exc).lower():
                raise
            connection.create_function(name, argument_count, fallback)

class InventoryDatabase(object):
    def __init__(self, path):
        self.path = str(path)
        if self.path != ":memory:":
            parent = os.path.dirname(os.path.abspath(self.path))
            if parent and not os.path.isdir(parent):
                os.makedirs(parent)
        self.connection = sqlite3.connect(self.path, timeout=20, isolation_level=None, check_same_thread=False)
        _ensure_sqlite_json_compatibility(self.connection)
        self.connection.row_factory = sqlite3.Row
        self.connection.create_aggregate("decimal_sum", 1, _DecimalSum)
        self.connection.create_function(
            "rasme_search_matches", -1,
            lambda query, *values: 1 if search_matches(query, *values) else 0,
        )
        self.connection.create_function(
            "rasme_decimal_positive", 1,
            lambda value: 1 if Decimal(str(value or "0")) > 0 else 0,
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
                raise RuntimeError("ساختار پایگاه موجودی از نسخه برنامه جدیدتر است.")
            conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL, description TEXT NOT NULL)")
            if current < 1:
                conn.execute("""CREATE TABLE inventory_sources(
                    id TEXT PRIMARY KEY, source_line_id TEXT NOT NULL UNIQUE,
                    consignment_id TEXT NOT NULL, consignment_no TEXT NOT NULL,
                    owner_party_id TEXT NOT NULL, owner_name TEXT NOT NULL,
                    product_id TEXT NOT NULL, product_code TEXT NOT NULL DEFAULT '', product_name TEXT NOT NULL,
                    cargo_mark TEXT NOT NULL DEFAULT '', grade TEXT NOT NULL DEFAULT '',
                    warehouse_id TEXT NOT NULL, warehouse_name TEXT NOT NULL,
                    base_unit_id TEXT NOT NULL, base_unit_name TEXT NOT NULL,
                    opening_quantity TEXT NOT NULL, created_at TEXT NOT NULL,
                    source_status TEXT NOT NULL DEFAULT 'فعال'
                )""")
                conn.execute("CREATE INDEX ix_inventory_sources_product ON inventory_sources(product_id,source_status)")
                conn.execute("CREATE INDEX ix_inventory_sources_owner ON inventory_sources(owner_party_id,source_status)")
                conn.execute("CREATE INDEX ix_inventory_sources_warehouse ON inventory_sources(warehouse_id,source_status)")
                conn.execute("""CREATE TABLE inventory_documents(
                    id TEXT PRIMARY KEY, document_no TEXT NOT NULL UNIQUE,
                    document_type TEXT NOT NULL CHECK(document_type IN ('انتقال','حواله خروج','تعدیل','انبارگردانی')),
                    status TEXT NOT NULL CHECK(status IN ('قطعی','لغوشده')),
                    document_date TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL, created_by_user_id TEXT NOT NULL
                )""")
                conn.execute("""CREATE TABLE inventory_ledger(
                    id TEXT PRIMARY KEY, source_id TEXT NOT NULL,
                    warehouse_id TEXT NOT NULL, warehouse_name TEXT NOT NULL,
                    document_id TEXT, event_type TEXT NOT NULL,
                    quantity_delta TEXT NOT NULL, stock_state TEXT NOT NULL DEFAULT 'قابل برداشت', occurred_at TEXT NOT NULL,
                    actor_user_id TEXT NOT NULL, details_json TEXT NOT NULL DEFAULT '{}',
                    FOREIGN KEY(source_id) REFERENCES inventory_sources(id) ON DELETE RESTRICT,
                    FOREIGN KEY(document_id) REFERENCES inventory_documents(id) ON DELETE RESTRICT
                )""")
                conn.execute("CREATE INDEX ix_inventory_ledger_source_time ON inventory_ledger(source_id,occurred_at,id)")
                conn.execute("CREATE INDEX ix_inventory_ledger_warehouse_time ON inventory_ledger(warehouse_id,occurred_at)")
                conn.execute("""CREATE TRIGGER trg_inventory_ledger_no_update BEFORE UPDATE ON inventory_ledger
                    BEGIN SELECT RAISE(ABORT,'inventory ledger is immutable'); END""")
                conn.execute("""CREATE TRIGGER trg_inventory_ledger_no_delete BEFORE DELETE ON inventory_ledger
                    BEGIN SELECT RAISE(ABORT,'inventory ledger is immutable'); END""")
                conn.execute("""CREATE TRIGGER trg_inventory_documents_no_delete BEFORE DELETE ON inventory_documents
                    BEGIN SELECT RAISE(ABORT,'inventory documents cannot be physically deleted'); END""")
                conn.execute("INSERT INTO schema_migrations(version,applied_at,description) VALUES(1,?,?)",
                             (now_text, "دفتر منابع موجودی، اسناد عملیاتی و گردش تغییرناپذیر"))
                conn.execute("PRAGMA user_version=1")
                current = 1
            if current < 2:
                conn.execute("""CREATE TABLE IF NOT EXISTS inventory_document_lines(
                    id TEXT PRIMARY KEY, document_id TEXT NOT NULL,
                    source_id TEXT NOT NULL, warehouse_id TEXT NOT NULL,
                    warehouse_name TEXT NOT NULL, base_unit_name TEXT NOT NULL,
                    book_quantity TEXT NOT NULL, counted_quantity TEXT,
                    variance_quantity TEXT NOT NULL, stock_state TEXT NOT NULL,
                    details_json TEXT NOT NULL DEFAULT '{}',
                    FOREIGN KEY(document_id) REFERENCES inventory_documents(id) ON DELETE RESTRICT,
                    FOREIGN KEY(source_id) REFERENCES inventory_sources(id) ON DELETE RESTRICT
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_inventory_doc_lines_document ON inventory_document_lines(document_id)")
                conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_inventory_document_lines_no_update BEFORE UPDATE ON inventory_document_lines
                    BEGIN SELECT RAISE(ABORT,'inventory document lines are immutable'); END""")
                conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_inventory_document_lines_no_delete BEFORE DELETE ON inventory_document_lines
                    BEGIN SELECT RAISE(ABORT,'inventory document lines are immutable'); END""")
                conn.execute("INSERT INTO schema_migrations(version,applied_at,description) VALUES(2,?,?)",
                             (now_text, "ثبت ردیف‌های immutable اسناد انبار و انبارگردانی"))
                conn.execute("PRAGMA user_version=2")
                current = 2
            if current < 3:
                conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_inventory_documents_no_update
                    BEFORE UPDATE ON inventory_documents
                    BEGIN SELECT RAISE(ABORT,'inventory documents are immutable'); END""")
                conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_inventory_sources_no_delete
                    BEFORE DELETE ON inventory_sources
                    BEGIN SELECT RAISE(ABORT,'inventory sources cannot be physically deleted'); END""")
                conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_inventory_sources_snapshot_immutable
                    BEFORE UPDATE ON inventory_sources
                    WHEN OLD.id != NEW.id
                      OR OLD.source_line_id != NEW.source_line_id
                      OR OLD.consignment_id != NEW.consignment_id
                      OR OLD.consignment_no != NEW.consignment_no
                      OR OLD.owner_party_id != NEW.owner_party_id
                      OR OLD.owner_name != NEW.owner_name
                      OR OLD.product_id != NEW.product_id
                      OR OLD.product_code != NEW.product_code
                      OR OLD.product_name != NEW.product_name
                      OR OLD.cargo_mark != NEW.cargo_mark
                      OR OLD.grade != NEW.grade
                      OR OLD.warehouse_id != NEW.warehouse_id
                      OR OLD.warehouse_name != NEW.warehouse_name
                      OR OLD.base_unit_id != NEW.base_unit_id
                      OR OLD.base_unit_name != NEW.base_unit_name
                      OR OLD.opening_quantity != NEW.opening_quantity
                      OR OLD.created_at != NEW.created_at
                    BEGIN SELECT RAISE(ABORT,'inventory source snapshots are immutable'); END""")
                conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_inventory_sources_status_transition
                    BEFORE UPDATE OF source_status ON inventory_sources
                    WHEN NOT (OLD.source_status='فعال' AND NEW.source_status='باطل‌شده')
                    BEGIN SELECT RAISE(ABORT,'invalid inventory source status transition'); END""")
                conn.execute("INSERT INTO schema_migrations(version,applied_at,description) VALUES(3,?,?)",
                             (now_text, "قفل‌کردن snapshot منابع و اسناد موجودی؛ منع حذف فیزیکی منابع"))
                conn.execute("PRAGMA user_version=3")
                current = 3
            if current < 4:
                # Generalize stock provenance without rewriting any Stage 8 rows.
                # Legacy consignment rows keep the default source_type='امانی'.
                for column, definition in (
                    ("source_type", "TEXT NOT NULL DEFAULT 'امانی'"),
                    ("source_document_id", "TEXT NOT NULL DEFAULT ''"),
                    ("source_document_no", "TEXT NOT NULL DEFAULT ''"),
                    ("supplier_party_id", "TEXT NOT NULL DEFAULT ''"),
                    ("supplier_name", "TEXT NOT NULL DEFAULT ''"),
                ):
                    columns = {row[1] for row in conn.execute("PRAGMA table_info(inventory_sources)").fetchall()}
                    if column not in columns:
                        conn.execute("ALTER TABLE inventory_sources ADD COLUMN {} {}".format(column, definition))
                conn.execute("CREATE INDEX IF NOT EXISTS ix_inventory_sources_type_doc ON inventory_sources(source_type,source_document_id)")
                conn.execute("DROP TRIGGER IF EXISTS trg_inventory_sources_snapshot_immutable")
                conn.execute("""CREATE TRIGGER trg_inventory_sources_snapshot_immutable
                    BEFORE UPDATE ON inventory_sources
                    WHEN OLD.id != NEW.id
                      OR OLD.source_line_id != NEW.source_line_id
                      OR OLD.consignment_id != NEW.consignment_id
                      OR OLD.consignment_no != NEW.consignment_no
                      OR OLD.owner_party_id != NEW.owner_party_id
                      OR OLD.owner_name != NEW.owner_name
                      OR OLD.product_id != NEW.product_id
                      OR OLD.product_code != NEW.product_code
                      OR OLD.product_name != NEW.product_name
                      OR OLD.cargo_mark != NEW.cargo_mark
                      OR OLD.grade != NEW.grade
                      OR OLD.warehouse_id != NEW.warehouse_id
                      OR OLD.warehouse_name != NEW.warehouse_name
                      OR OLD.base_unit_id != NEW.base_unit_id
                      OR OLD.base_unit_name != NEW.base_unit_name
                      OR OLD.opening_quantity != NEW.opening_quantity
                      OR OLD.created_at != NEW.created_at
                      OR OLD.source_type != NEW.source_type
                      OR OLD.source_document_id != NEW.source_document_id
                      OR OLD.source_document_no != NEW.source_document_no
                      OR OLD.supplier_party_id != NEW.supplier_party_id
                      OR OLD.supplier_name != NEW.supplier_name
                    BEGIN SELECT RAISE(ABORT,'inventory source snapshots are immutable'); END""")
                conn.execute("INSERT INTO schema_migrations(version,applied_at,description) VALUES(4,?,?)",
                             (now_text, "پشتیبانی از منابع خرید فروشگاه در کنار منابع امانی؛ حفظ سوابق مرحله هشتم"))
                conn.execute("PRAGMA user_version=4")
                current = 4
            if current < 5:
                conn.execute("""CREATE TABLE IF NOT EXISTS inventory_external_events(
                    external_event_id TEXT PRIMARY KEY, source_id TEXT NOT NULL, ledger_id TEXT NOT NULL,
                    event_type TEXT NOT NULL, created_at TEXT NOT NULL,
                    FOREIGN KEY(source_id) REFERENCES inventory_sources(id) ON DELETE RESTRICT,
                    FOREIGN KEY(ledger_id) REFERENCES inventory_ledger(id) ON DELETE RESTRICT
                )""")
                conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_inventory_external_events_no_update
                    BEFORE UPDATE ON inventory_external_events BEGIN SELECT RAISE(ABORT,'external inventory events are immutable'); END""")
                conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_inventory_external_events_no_delete
                    BEFORE DELETE ON inventory_external_events BEGIN SELECT RAISE(ABORT,'external inventory events are immutable'); END""")
                conn.execute("INSERT INTO schema_migrations(version,applied_at,description) VALUES(5,?,?)",
                             (now_text, "کلیدهای یکتای رویداد خارجی برای جلوگیری از ثبت دوباره عملیات همگام‌سازی خرید"))
                conn.execute("PRAGMA user_version=5")
                current = 5
            if current < 6:
                columns = {row[1] for row in conn.execute("PRAGMA table_info(inventory_sources)").fetchall()}
                for column, definition in (
                    ("commission_mode", "TEXT NOT NULL DEFAULT 'بدون قرارداد'"),
                    ("commission_value", "TEXT NOT NULL DEFAULT ''"),
                    ("commission_unit_id", "TEXT NOT NULL DEFAULT ''"),
                    ("commission_unit_name", "TEXT NOT NULL DEFAULT ''"),
                    ("commission_factor_to_base", "TEXT NOT NULL DEFAULT ''"),
                ):
                    if column not in columns:
                        conn.execute("ALTER TABLE inventory_sources ADD COLUMN {} {}".format(column, definition))
                conn.execute("DROP TRIGGER IF EXISTS trg_inventory_sources_snapshot_immutable")
                conn.execute("CREATE TRIGGER trg_inventory_sources_snapshot_immutable BEFORE UPDATE ON inventory_sources "
                             "WHEN OLD.id != NEW.id OR OLD.source_line_id != NEW.source_line_id "
                             "OR OLD.consignment_id != NEW.consignment_id OR OLD.consignment_no != NEW.consignment_no "
                             "OR OLD.owner_party_id != NEW.owner_party_id OR OLD.owner_name != NEW.owner_name "
                             "OR OLD.product_id != NEW.product_id OR OLD.product_code != NEW.product_code "
                             "OR OLD.product_name != NEW.product_name OR OLD.cargo_mark != NEW.cargo_mark "
                             "OR OLD.grade != NEW.grade OR OLD.warehouse_id != NEW.warehouse_id "
                             "OR OLD.warehouse_name != NEW.warehouse_name OR OLD.base_unit_id != NEW.base_unit_id "
                             "OR OLD.base_unit_name != NEW.base_unit_name OR OLD.opening_quantity != NEW.opening_quantity "
                             "OR OLD.created_at != NEW.created_at OR OLD.source_type != NEW.source_type "
                             "OR OLD.source_document_id != NEW.source_document_id OR OLD.source_document_no != NEW.source_document_no "
                             "OR OLD.supplier_party_id != NEW.supplier_party_id OR OLD.supplier_name != NEW.supplier_name "
                             "OR OLD.commission_mode != NEW.commission_mode OR OLD.commission_value != NEW.commission_value "
                             "OR OLD.commission_unit_id != NEW.commission_unit_id "
                             "OR OLD.commission_unit_name != NEW.commission_unit_name "
                             "OR OLD.commission_factor_to_base != NEW.commission_factor_to_base "
                             "BEGIN SELECT RAISE(ABORT,'inventory source snapshots are immutable'); END")
                conn.execute("INSERT INTO schema_migrations(version,applied_at,description) VALUES(6,?,?)",
                             (now_text, "ثبت snapshot قرارداد حق‌العمل در منبع موجودی و قفل‌کردن آن"))
                conn.execute("PRAGMA user_version=6")
                current = 6
            if current < 7:
                conn.execute("""CREATE TABLE IF NOT EXISTS inventory_source_commission_contracts(
                    id TEXT PRIMARY KEY, source_id TEXT NOT NULL,
                    commission_mode TEXT NOT NULL,
                    commission_value TEXT NOT NULL,
                    commission_unit_name TEXT NOT NULL,
                    commission_factor_to_base TEXT NOT NULL,
                    created_at TEXT NOT NULL, actor_user_id TEXT NOT NULL,
                    reason TEXT NOT NULL DEFAULT '',
                    FOREIGN KEY(source_id) REFERENCES inventory_sources(id) ON DELETE RESTRICT
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_inventory_source_commission_contracts_source ON inventory_source_commission_contracts(source_id,created_at,id)")
                conn.execute("CREATE TRIGGER IF NOT EXISTS trg_inventory_source_contract_no_update BEFORE UPDATE ON inventory_source_commission_contracts BEGIN SELECT RAISE(ABORT,'source commission contracts are immutable'); END")
                conn.execute("CREATE TRIGGER IF NOT EXISTS trg_inventory_source_contract_no_delete BEFORE DELETE ON inventory_source_commission_contracts BEGIN SELECT RAISE(ABORT,'source commission contracts are immutable'); END")
                conn.execute("INSERT INTO schema_migrations(version,applied_at,description) VALUES(7,?,?)",
                             (now_text, "افزودن الحاقیه تغییرناپذیر قرارداد برای منابع قدیمیِ بدون قرارداد"))
                conn.execute("PRAGMA user_version=7")
                current = 7
            if current < 8:
                # Preserve the actual source document date/time for chronological
                # ordering in stock reports and sales source pickers.  The
                # one-time blank-to-value enrichment below also lets legacy
                # consignment rows receive their original date on the next sync.
                columns = {row[1] for row in conn.execute("PRAGMA table_info(inventory_sources)").fetchall()}
                for column in ("source_document_date", "source_document_created_at"):
                    if column not in columns:
                        conn.execute("ALTER TABLE inventory_sources ADD COLUMN {} TEXT NOT NULL DEFAULT ''".format(column))
                conn.execute("DROP TRIGGER IF EXISTS trg_inventory_sources_snapshot_immutable")
                conn.execute("""CREATE TRIGGER trg_inventory_sources_snapshot_immutable
                    BEFORE UPDATE ON inventory_sources
                    WHEN OLD.id != NEW.id OR OLD.source_line_id != NEW.source_line_id
                      OR OLD.consignment_id != NEW.consignment_id OR OLD.consignment_no != NEW.consignment_no
                      OR OLD.owner_party_id != NEW.owner_party_id OR OLD.owner_name != NEW.owner_name
                      OR OLD.product_id != NEW.product_id OR OLD.product_code != NEW.product_code
                      OR OLD.product_name != NEW.product_name OR OLD.cargo_mark != NEW.cargo_mark
                      OR OLD.grade != NEW.grade OR OLD.warehouse_id != NEW.warehouse_id
                      OR OLD.warehouse_name != NEW.warehouse_name OR OLD.base_unit_id != NEW.base_unit_id
                      OR OLD.base_unit_name != NEW.base_unit_name OR OLD.opening_quantity != NEW.opening_quantity
                      OR OLD.created_at != NEW.created_at OR OLD.source_type != NEW.source_type
                      OR OLD.source_document_id != NEW.source_document_id OR OLD.source_document_no != NEW.source_document_no
                      OR OLD.supplier_party_id != NEW.supplier_party_id OR OLD.supplier_name != NEW.supplier_name
                      OR OLD.commission_mode != NEW.commission_mode OR OLD.commission_value != NEW.commission_value
                      OR OLD.commission_unit_id != NEW.commission_unit_id
                      OR OLD.commission_unit_name != NEW.commission_unit_name
                      OR OLD.commission_factor_to_base != NEW.commission_factor_to_base
                      OR (OLD.source_document_date != '' AND OLD.source_document_date != NEW.source_document_date)
                      OR (OLD.source_document_created_at != '' AND OLD.source_document_created_at != NEW.source_document_created_at)
                    BEGIN SELECT RAISE(ABORT,'inventory source snapshots are immutable'); END""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_inventory_sources_document_date ON inventory_sources(source_document_date,source_document_created_at)")
                conn.execute("INSERT INTO schema_migrations(version,applied_at,description) VALUES(8,?,?)",
                             (now_text, "ذخیره تاریخ و زمان سند منشأ برای ترتیب یکپارچه گزارش‌های موجودی"))
                conn.execute("PRAGMA user_version=8")
                current = 8
            if current < 9:
                columns = {row[1] for row in conn.execute("PRAGMA table_info(inventory_sources)").fetchall()}
                if "unit_cost_minor" not in columns:
                    conn.execute("ALTER TABLE inventory_sources ADD COLUMN unit_cost_minor INTEGER NOT NULL DEFAULT 0")
                conn.execute("""CREATE TABLE IF NOT EXISTS inventory_valuation_settings(
                    setting_key TEXT PRIMARY KEY, setting_value TEXT NOT NULL, updated_at TEXT NOT NULL,
                    updated_by_user_id TEXT NOT NULL DEFAULT ''
                )""")
                conn.execute("""CREATE TABLE IF NOT EXISTS inventory_valuation_ledger(
                    id TEXT PRIMARY KEY, event_key TEXT NOT NULL UNIQUE, product_id TEXT NOT NULL,
                    warehouse_id TEXT NOT NULL, source_id TEXT NOT NULL DEFAULT '', event_type TEXT NOT NULL,
                    quantity_delta TEXT NOT NULL, value_delta_minor INTEGER NOT NULL,
                    unit_cost_minor TEXT NOT NULL, occurred_at TEXT NOT NULL, actor_user_id TEXT NOT NULL,
                    details_json TEXT NOT NULL DEFAULT '{}'
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_inventory_valuation_pool ON inventory_valuation_ledger(product_id,warehouse_id,occurred_at,id)")
                conn.execute("CREATE TRIGGER IF NOT EXISTS trg_inventory_source_cost_immutable BEFORE UPDATE OF unit_cost_minor ON inventory_sources WHEN OLD.unit_cost_minor IS NOT NEW.unit_cost_minor BEGIN SELECT RAISE(ABORT,'inventory source cost snapshot is immutable'); END")
                conn.execute("CREATE TRIGGER IF NOT EXISTS trg_inventory_valuation_ledger_no_update BEFORE UPDATE ON inventory_valuation_ledger BEGIN SELECT RAISE(ABORT,'inventory valuation ledger is immutable'); END")
                conn.execute("CREATE TRIGGER IF NOT EXISTS trg_inventory_valuation_ledger_no_delete BEFORE DELETE ON inventory_valuation_ledger BEGIN SELECT RAISE(ABORT,'inventory valuation ledger is immutable'); END")
                conn.execute("INSERT OR IGNORE INTO inventory_valuation_settings(setting_key,setting_value,updated_at,updated_by_user_id) VALUES('method','میانگین موزون متحرک',?,'system')", (now_text,))
                conn.execute("INSERT INTO schema_migrations(version,applied_at,description) VALUES(9,?,?)", (now_text, "پایهٔ روش ارزش‌گذاری موجودی و دفتر تغییرناپذیر بهای تمام‌شده"))
                conn.execute("PRAGMA user_version=9")
            if current < 10:
                # Physical inventory and its cost valuation have different failure
                # domains.  A sale must be able to post its physical movement even
                # when FIFO/weighted-average costing needs a later review.
                conn.execute("""CREATE TABLE IF NOT EXISTS inventory_valuation_outbox(
                    event_key TEXT PRIMARY KEY,
                    source_id TEXT NOT NULL,
                    product_id TEXT NOT NULL,
                    warehouse_id TEXT NOT NULL,
                    quantity TEXT NOT NULL,
                    event_type TEXT NOT NULL DEFAULT 'فروش',
                    actor_user_id TEXT NOT NULL DEFAULT 'system',
                    details_json TEXT NOT NULL DEFAULT '{}',
                    occurred_at TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'در انتظار ثبت',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    processed_at TEXT
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_inventory_valuation_outbox_pending "
                             "ON inventory_valuation_outbox(status,product_id,warehouse_id,occurred_at,created_at)")
                conn.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at,description) VALUES(10,?,?)",
                             (now_text, "جداسازی ثبت فیزیکی موجودی از صف ارزش‌گذاری و FIFO"))
                conn.execute("PRAGMA user_version=10")
            # Supports exact grouped inventory balances without loading every
            # ledger event into Python on dashboard refresh.
            conn.execute("CREATE INDEX IF NOT EXISTS ix_inventory_ledger_balance "
                         "ON inventory_ledger(source_id,warehouse_id,stock_state)")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_inventory_sources_status_document "
                         "ON inventory_sources(source_status,source_document_date DESC,source_document_created_at DESC,created_at DESC)")

    def close(self):
        self.connection.close()


class InventoryService(object):
    def __init__(self, database, numbering_service=None, purchase_database=None):
        self.database = database
        self.numbering_service = numbering_service
        # PurchaseDatabase is a separate SQLite store. It is injected by the
        # application controller after both databases are initialized so legacy
        # owned-stock valuation can be reconstructed from real confirmed lines.
        self.purchase_database = purchase_database

    # STAGE571_STORAGE_PATH_METADATA
    def get_storage_path(self):
        """Return the active SQLite main-file path through the read-only service API."""
        try:
            row = self.database.connection.execute("PRAGMA database_list").fetchone()
            if row is not None:
                try:
                    path = str(row["file"] or "")
                except (KeyError, TypeError):
                    path = str(row[2] or "")
                if path:
                    return os.path.realpath(path)
        except Exception:
            pass
        return str(getattr(self.database, "path", "") or ":memory:")

    def get_valuation_method(self):
        from .inventory_valuation import MOVING_AVERAGE, validate_valuation_method
        row = self.database.connection.execute(
            "SELECT setting_value FROM inventory_valuation_settings WHERE setting_key='method'"
        ).fetchone()
        return validate_valuation_method(row[0] if row else MOVING_AVERAGE)

    def set_valuation_method(self, method, actor_user_id="system", reason=""):
        """Set the valuation policy for future postings; historical ledger rows stay immutable."""
        from .inventory_valuation import validate_valuation_method
        method = validate_valuation_method(method)
        actor = str(actor_user_id or "system")
        now = _now()
        with self.database.transaction() as conn:
            row = conn.execute("SELECT setting_value FROM inventory_valuation_settings WHERE setting_key='method'").fetchone()
            old = str(row[0]) if row else "میانگین موزون متحرک"
            if old != method:
                posted = conn.execute("SELECT 1 FROM inventory_valuation_ledger WHERE product_id<>'' AND event_type<>'تغییر روش ارزش‌گذاری' LIMIT 1").fetchone()
                if posted:
                    raise InventoryError("پس از ثبت گردش‌های دارای بهای تمام‌شده، تغییر روش به‌صورت مستقیم مجاز نیست؛ ابتدا باید فرایند رسمی تجدید ارزش و تطبیق حسابداری اجرا شود.")
                conn.execute("INSERT INTO inventory_valuation_settings(setting_key,setting_value,updated_at,updated_by_user_id) VALUES('method',?,?,?) ON CONFLICT(setting_key) DO UPDATE SET setting_value=excluded.setting_value,updated_at=excluded.updated_at,updated_by_user_id=excluded.updated_by_user_id",
                             (method, now, actor))
                conn.execute("INSERT INTO inventory_valuation_ledger(id,event_key,product_id,warehouse_id,source_id,event_type,quantity_delta,value_delta_minor,unit_cost_minor,occurred_at,actor_user_id,details_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                             (_id(), "policy-change:{}:{}".format(now, actor), "", "", "", "تغییر روش ارزش‌گذاری", "0", 0, "0", now, actor,
                              json.dumps({"from": old, "to": method, "reason": str(reason or "")}, ensure_ascii=False)))
        return method

    def _legacy_purchase_unit_cost(self, source):
        """Recover a defensible immutable cost for legacy store-owned purchase stock.

        Newer purchase outbox events carry a full cost snapshot. Some historical
        outbox rows only contain product/quantity fields, so fall back to the
        confirmed immutable purchase line and its shop-borne freight allocation.
        Never use VAT or invent a cost when the source document is unavailable.
        """
        source_line_ref = str(source['source_line_id'] or '')
        if not source_line_ref.startswith('purchase:'):
            return Decimal('0'), ''
        purchase_database = getattr(self, 'purchase_database', None)
        if purchase_database is None:
            return Decimal('0'), ''
        line_id = source_line_ref[len('purchase:'):]
        conn = purchase_database.connection

        # First use the immutable cost snapshot attached to recent purchase events.
        try:
            rows = conn.execute("""SELECT payload_json
                FROM purchase_outbox WHERE event_type='ورود خرید' AND reference_line_id=?
                ORDER BY created_at DESC,id DESC""", (line_id,)).fetchall()
        except Exception:
            rows = []
        for row in rows:
            try:
                payload = json.loads(row['payload_json'] or '{}')
                line = payload.get('line') or {}
                qty = Decimal(str(line.get('base_quantity') or '0'))
                value = int(line.get('net_tax_basis_minor') or 0) + int(line.get('capitalized_freight_minor') or 0)
                if qty > 0 and value > 0:
                    return Decimal(value) / qty, 'purchase_outbox_cost_snapshot'
            except (KeyError, TypeError, ValueError, InvalidOperation):
                continue

        # Legacy events may not have cost fields. The confirmed purchase line is
        # the source of truth; exclude drafts/deleted invoices and validate that
        # it still points at this inventory source's original document.
        try:
            row = conn.execute("""SELECT l.*, i.id AS confirmed_invoice_id,
                    i.status AS invoice_status, i.is_deleted AS invoice_is_deleted,
                    i.document_no AS invoice_document_no
                FROM purchase_invoice_lines l
                JOIN purchase_invoices i ON i.id=l.invoice_id
                WHERE l.id=? LIMIT 1""", (line_id,)).fetchone()
        except Exception:
            row = None
        if not row:
            return Decimal('0'), ''
        if str(row['invoice_status'] or '') != 'تأییدشده' or int(row['invoice_is_deleted'] or 0):
            return Decimal('0'), ''
        source_document_id = str(source['source_document_id'] or '')
        if source_document_id and source_document_id != str(row['confirmed_invoice_id']):
            return Decimal('0'), ''

        try:
            qty = Decimal(str(row['base_quantity'] or '0'))
            basis = int(row['net_tax_basis_minor'] or 0)
        except (TypeError, ValueError, InvalidOperation):
            return Decimal('0'), ''
        if qty <= 0 or basis <= 0:
            return Decimal('0'), ''

        # Capitalize only the share borne by the shop. Reuse the same deterministic
        # proportional allocation rule as purchase confirmation, including the
        # final minor-unit remainder distribution.
        try:
            freight_row = conn.execute(
                "SELECT COALESCE(SUM(shop_share_amount),0) FROM purchase_transport_costs WHERE invoice_id=?",
                (str(row['confirmed_invoice_id']),),
            ).fetchone()
            shop_freight = max(0, int(freight_row[0] or 0)) if freight_row else 0
            lines = conn.execute("""SELECT id,net_tax_basis_minor FROM purchase_invoice_lines
                WHERE invoice_id=? AND line_no>0 ORDER BY line_no,id""",
                (str(row['confirmed_invoice_id']),)).fetchall()
        except Exception:
            shop_freight, lines = 0, []
        allocated_freight = 0
        if shop_freight and lines:
            weights = [max(0, int(item['net_tax_basis_minor'] or 0)) for item in lines]
            total_weight = sum(weights)
            if total_weight > 0:
                shares, fractions, allocated = [], [], 0
                for idx, weight in enumerate(weights):
                    raw_share = Decimal(shop_freight) * Decimal(weight) / Decimal(total_weight)
                    floor_share = int(raw_share)
                    shares.append(floor_share)
                    fractions.append((raw_share - Decimal(floor_share), idx))
                    allocated += floor_share
                remainder = shop_freight - allocated
                for _fraction, idx in sorted(fractions, key=lambda pair: (-pair[0], pair[1]))[:remainder]:
                    shares[idx] += 1
                for item, share in zip(lines, shares):
                    if str(item['id']) == line_id:
                        allocated_freight = int(share)
                        break
        value = basis + allocated_freight
        if value <= 0:
            return Decimal('0'), ''
        return Decimal(value) / qty, 'purchase_invoice_line_reconstruction'

    def _repair_legacy_owned_valuation_gap(self, conn, product_id, warehouse_id, required_qty,
                                             actor_user_id, current_pool_qty, current_pool_value, method,
                                             current_source_id="", replay_pending=False):
        """Repair legacy store-owned stock layers missing from the valuation ledger.

        This only adds an immutable positive valuation layer when (a) the physical
        inventory ledger proves that owned stock exists in this warehouse, (b) the
        valuation ledger is short of that physical quantity, and (c) an active owned
        source has no positive valuation layer in this warehouse.  It never repairs
        consigned stock, never overwrites historical ledger rows, and refuses to
        invent a cost when no defensible unit cost is available.
        """
        physical_row = conn.execute("""SELECT COALESCE(decimal_sum(l.quantity_delta),'0') quantity
            FROM inventory_ledger l JOIN inventory_sources s ON s.id=l.source_id
            WHERE s.product_id=? AND s.source_status='فعال'
              AND COALESCE(s.source_type,'')<>'امانی'
              AND l.warehouse_id=? AND l.stock_state='قابل برداشت'""",
            (str(product_id), str(warehouse_id))).fetchone()
        # A normal sale reaches this function before its valuation request is
        # queued, so restore just this sale's physical deduction for comparison.
        # A delayed replay is different: several physical sales may already be
        # posted while their cost requests wait in the valuation outbox. Restore
        # every pending quantity so the first replay reconstructs the pool that
        # existed before the first unvalued sale, not a distorted partial pool.
        physical_qty = Decimal(str(physical_row['quantity'] or '0'))
        if replay_pending:
            pending_total = conn.execute("""SELECT COALESCE(decimal_sum(quantity),'0') quantity
                FROM inventory_valuation_outbox WHERE product_id=? AND warehouse_id=?
                  AND event_type='فروش' AND status='در انتظار ثبت'""",
                (str(product_id), str(warehouse_id))).fetchone()
            physical_qty += Decimal(str(pending_total['quantity'] or '0'))
        else:
            physical_qty += Decimal(str(required_qty or '0'))
        pool_qty = Decimal(str(current_pool_qty or '0'))
        pool_value = int(current_pool_value or 0)
        if physical_qty <= pool_qty:
            # Some legacy purchases posted their physical quantity into the value
            # ledger with unit cost zero. A quantity-only row is not a valid FIFO
            # cost layer. If the source's physical balance exactly matches its
            # valuation quantity, add a value-only immutable correction from the
            # confirmed purchase line rather than adding the quantity twice.
            zero_cost_candidates = conn.execute("""SELECT s.*,
                    COALESCE((SELECT decimal_sum(l.quantity_delta) FROM inventory_ledger l
                        WHERE l.source_id=s.id AND l.warehouse_id=?
                          AND l.stock_state='قابل برداشت'),'0') AS physical_balance
                FROM inventory_sources s
                WHERE s.product_id=? AND s.source_status='فعال'
                  AND COALESCE(s.source_type,'')<>'امانی'
                  AND rasme_decimal_positive(COALESCE((SELECT decimal_sum(l.quantity_delta)
                        FROM inventory_ledger l WHERE l.source_id=s.id AND l.warehouse_id=?
                          AND l.stock_state='قابل برداشت'),'0'))=1
                ORDER BY COALESCE(NULLIF(s.source_document_date,''),s.created_at),
                         COALESCE(NULLIF(s.source_document_created_at,''),s.created_at),s.id""",
                (str(warehouse_id), str(product_id), str(warehouse_id))).fetchall()
            value_only_repaired = False
            for candidate in zero_cost_candidates:
                physical_balance = Decimal(str(candidate['physical_balance'] or '0'))
                if replay_pending:
                    source_pending = conn.execute("""SELECT COALESCE(decimal_sum(quantity),'0') quantity
                        FROM inventory_valuation_outbox WHERE source_id=? AND product_id=? AND warehouse_id=?
                          AND event_type='فروش' AND status='در انتظار ثبت'""",
                        (str(candidate['id']), str(product_id), str(warehouse_id))).fetchone()
                    physical_balance += Decimal(str(source_pending['quantity'] or '0'))
                elif str(candidate['id']) == str(current_source_id or ''):
                    physical_balance += Decimal(str(required_qty or '0'))
                if physical_balance <= 0:
                    continue
                source_value_row = conn.execute("""SELECT COALESCE(decimal_sum(quantity_delta),'0') quantity,
                        COALESCE(SUM(value_delta_minor),0) value_minor
                    FROM inventory_valuation_ledger WHERE product_id=? AND warehouse_id=? AND source_id=?
                      AND event_type<>'تغییر روش ارزش‌گذاری'""",
                    (str(product_id), str(warehouse_id), str(candidate['id']))).fetchone()
                source_value_qty = Decimal(str(source_value_row['quantity'] or '0'))
                source_value = int(source_value_row['value_minor'] or 0)
                # Only touch a source where quantity is already fully represented
                # by that same source's layer. FIFO can allocate physical source B
                # against older cost layer A, so mismatched source-level quantities
                # are intentionally left for review rather than guessed.
                # This repair is only for a quantity layer whose value is exactly
                # zero. A partially valued layer is not evidence of a zero-cost
                # purchase; topping it up would manufacture inventory value.
                if source_value_qty <= 0 or source_value_qty != physical_balance or source_value != 0:
                    continue
                unit_cost = Decimal(str(candidate['unit_cost_minor'] or '0'))
                if unit_cost <= 0:
                    unit_cost, _basis = self._legacy_purchase_unit_cost(candidate)
                if unit_cost <= 0:
                    continue
                target_value = int((source_value_qty * unit_cost).quantize(
                    Decimal('1'), rounding=__import__('decimal').ROUND_HALF_UP))
                missing_value = target_value - source_value
                if missing_value <= 0:
                    continue
                repair_key = 'legacy-stock-cost-value-repair:{}:{}'.format(warehouse_id, candidate['id'])
                details = {
                    'repair_type': 'legacy_zero_cost_layer_value_only',
                    'source_id': str(candidate['id']),
                    'source_document_no': str(candidate['source_document_no'] or candidate['consignment_no'] or ''),
                    'valuation_quantity_unchanged': str(source_value_qty),
                    'unit_cost_minor': str(unit_cost),
                    'value_added_minor': int(missing_value),
                    'reason': 'تکمیل بهای لایهٔ موجودی قدیمی بدون افزودن دوبارهٔ مقدار فیزیکی',
                }
                conn.execute("""INSERT OR IGNORE INTO inventory_valuation_ledger(
                    id,event_key,product_id,warehouse_id,source_id,event_type,quantity_delta,
                    value_delta_minor,unit_cost_minor,occurred_at,actor_user_id,details_json
                ) VALUES(?,?,?,?,?,'تکمیل بهای لایهٔ موجودی قدیمی','0',?,?,?,?,?)""",
                    (_id(), repair_key, str(product_id), str(warehouse_id), str(candidate['id']),
                     int(missing_value), str(unit_cost), _now(), str(actor_user_id),
                     json.dumps(details, ensure_ascii=False)))
                if conn.execute('SELECT changes()').fetchone()[0]:
                    value_only_repaired = True
            if value_only_repaired:
                updated_pool = conn.execute("""SELECT COALESCE(decimal_sum(quantity_delta),'0') quantity,
                        COALESCE(SUM(value_delta_minor),0) value_minor
                    FROM inventory_valuation_ledger WHERE product_id=? AND warehouse_id=?
                      AND event_type<>'تغییر روش ارزش‌گذاری'""",
                    (str(product_id), str(warehouse_id))).fetchone()
                pool_qty = Decimal(str(updated_pool['quantity'] or '0'))
                pool_value = int(updated_pool['value_minor'] or 0)
            if physical_qty <= pool_qty:
                return {"repaired_quantity": Decimal('0'), "physical_quantity": physical_qty,
                        "valuation_quantity": pool_qty, "valuation_value_minor": pool_value,
                        "reason": "legacy_zero_cost_values_repaired" if value_only_repaired else "valuation_not_below_physical"}

        gap = physical_qty - pool_qty
        candidates = conn.execute("""SELECT s.*,
                COALESCE((SELECT decimal_sum(l.quantity_delta) FROM inventory_ledger l
                    WHERE l.source_id=s.id AND l.warehouse_id=?
                      AND l.stock_state='قابل برداشت'),'0') AS physical_balance
            FROM inventory_sources s
            WHERE s.product_id=? AND s.source_status='فعال'
              AND COALESCE(s.source_type,'')<>'امانی'
              AND rasme_decimal_positive(COALESCE((SELECT decimal_sum(l.quantity_delta)
                    FROM inventory_ledger l WHERE l.source_id=s.id AND l.warehouse_id=?
                      AND l.stock_state='قابل برداشت'),'0'))=1
              AND NOT EXISTS (SELECT 1 FROM inventory_valuation_ledger v
                    WHERE v.product_id=s.product_id AND v.warehouse_id=? AND v.source_id=s.id
                      AND v.event_type<>'تغییر روش ارزش‌گذاری'
                      AND rasme_decimal_positive(v.quantity_delta)=1)
            ORDER BY COALESCE(NULLIF(s.source_document_date,''),s.created_at),
                     COALESCE(NULLIF(s.source_document_created_at,''),s.created_at),s.id""",
            (str(warehouse_id), str(product_id), str(warehouse_id), str(warehouse_id))).fetchall()

        repaired = Decimal('0')
        for candidate in candidates:
            if gap <= 0:
                break
            balance = Decimal(str(candidate['physical_balance'] or '0'))
            if replay_pending:
                source_pending = conn.execute("""SELECT COALESCE(decimal_sum(quantity),'0') quantity
                    FROM inventory_valuation_outbox WHERE source_id=? AND product_id=? AND warehouse_id=?
                      AND event_type='فروش' AND status='در انتظار ثبت'""",
                    (str(candidate['id']), str(product_id), str(warehouse_id))).fetchone()
                balance += Decimal(str(source_pending['quantity'] or '0'))
            elif str(candidate['id']) == str(current_source_id or ''):
                # The selected source's physical sale deduction is already in the
                # ledger, but its valuation debit has not been written yet.
                balance += Decimal(str(required_qty or '0'))
            if balance <= 0:
                continue
            unit_cost = Decimal(str(candidate['unit_cost_minor'] or '0'))
            cost_basis = 'source_unit_cost_snapshot'
            if unit_cost <= 0:
                unit_cost, recovered_basis = self._legacy_purchase_unit_cost(candidate)
                if unit_cost > 0:
                    cost_basis = recovered_basis
            if unit_cost <= 0:
                # Moving average can safely use the existing pool average. FIFO must
                # keep a source-specific cost, so it refuses to manufacture a layer.
                if method != 'FIFO' and pool_qty > 0 and pool_value > 0:
                    unit_cost = Decimal(pool_value) / pool_qty
                    cost_basis = 'existing_pool_weighted_average_fallback'
                else:
                    continue
            add_qty = min(balance, gap)
            value_minor = int((add_qty * unit_cost).quantize(
                Decimal('1'), rounding=__import__('decimal').ROUND_HALF_UP))
            now = _now()
            event_key = 'legacy-stock-valuation-repair:{}:{}'.format(warehouse_id, candidate['id'])
            details = {
                'repair_type': 'legacy_owned_stock_missing_valuation_layer',
                'source_id': str(candidate['id']),
                'source_document_no': str(candidate['source_document_no'] or candidate['consignment_no'] or ''),
                'physical_balance_before_repair': str(balance),
                'quantity_added': str(add_qty),
                'unit_cost_minor': str(unit_cost),
                'cost_basis': cost_basis,
                'reason': 'تکمیل لایهٔ بهای تمام‌شدهٔ موجودی قدیمیِ فروشگاه؛ بدون تغییر گردش فیزیکی',
            }
            conn.execute("""INSERT OR IGNORE INTO inventory_valuation_ledger(
                id,event_key,product_id,warehouse_id,source_id,event_type,quantity_delta,
                value_delta_minor,unit_cost_minor,occurred_at,actor_user_id,details_json
            ) VALUES(?,?,?,?,?,'اصلاح ارزش‌گذاری موجودی قدیمی',?,?,?,?,?,?)""",
                (_id(), event_key, str(product_id), str(warehouse_id), str(candidate['id']),
                 str(add_qty), value_minor, str(unit_cost), now, str(actor_user_id),
                 json.dumps(details, ensure_ascii=False)))
            # Do not overstate a repair if the idempotency key already existed.
            inserted = conn.execute('SELECT changes()').fetchone()[0]
            if inserted:
                repaired += add_qty
                gap -= add_qty
        updated = conn.execute("""SELECT decimal_sum(quantity_delta) quantity,
                COALESCE(SUM(value_delta_minor),0) value_minor
            FROM inventory_valuation_ledger WHERE product_id=? AND warehouse_id=?
              AND event_type<>'تغییر روش ارزش‌گذاری'""",
            (str(product_id), str(warehouse_id))).fetchone()
        new_qty = Decimal(str(updated['quantity'] or '0'))
        new_value = int(updated['value_minor'] or 0)
        if new_qty < Decimal(str(required_qty)):
            raise InventoryError(
                'ثبت خروج متوقف شد: موجودی فیزیکی وجود دارد، اما دفتر بهای تمام‌شدهٔ آن ناقص است '
                '(موجودی قابل برداشت: {}، مقدار خروج: {}، موجودی ارزش‌گذاری‌شده: {}). '
                'اصلاح خودکار فقط وقتی انجام می‌شود که منبع قدیمی و بهای معتبر آن قابل تشخیص باشد؛ '
                'منبع خرید یا بهای تمام‌شده را بررسی کنید.'.format(
                    physical_qty, required_qty, new_qty))
        return {"repaired_quantity": repaired, "physical_quantity": physical_qty,
                "valuation_quantity": new_qty, "valuation_value_minor": new_value,
                "reason": "legacy_value_layers_repaired" if repaired else "valuation_layer_available"}

    def _record_owned_valuation_movement(self, conn, source, warehouse_id, quantity_delta,
                                        event_type, event_key, actor_user_id, details,
                                        occurred_at=None, method_override=None,
                                        replay_pending=False):
        """Append a valued movement for store-owned stock; never values consignment."""
        if str(source["source_type"] or "") == "امانی":
            return None
        qty_delta = Decimal(str(quantity_delta))
        if qty_delta == 0:
            return None
        details = dict(details or {})
        if event_type == "فروش":
            details.setdefault("requested_source_id", str(source["id"]))
        product_id = str(source["product_id"] or "")
        if not product_id:
            raise InventoryError("برای ارزش‌گذاری، شناسه کالای منبع موجودی الزامی است.")
        pool = conn.execute("""SELECT decimal_sum(quantity_delta) quantity,
            COALESCE(SUM(value_delta_minor),0) value_minor
            FROM inventory_valuation_ledger WHERE product_id=? AND warehouse_id=?
            AND event_type<>'تغییر روش ارزش‌گذاری'""",
            (product_id, str(warehouse_id))).fetchone()
        pool_qty = Decimal(str(pool["quantity"] or "0"))
        pool_value = int(pool["value_minor"] or 0)
        method_row = conn.execute("SELECT setting_value FROM inventory_valuation_settings WHERE setting_key='method'").fetchone()
        from .inventory_valuation import validate_valuation_method
        method = validate_valuation_method(
            str(method_override or (details.get("method") if isinstance(details, dict) else "")
                or (method_row[0] if method_row else "میانگین موزون متحرک"))
        )
        fifo_allocations = None
        if qty_delta < 0:
            qty = -qty_delta
            if event_type == "فروش":
                # Legacy pre-valuation stock can be physically available but absent
                # from the newer value ledger. Repair only proven owned-source gaps;
                # this runs inside the same inventory transaction as the sale.
                valuation_repair = self._repair_legacy_owned_valuation_gap(
                    conn, product_id, warehouse_id, qty, actor_user_id,
                    pool_qty, pool_value, method, current_source_id=source['id'],
                    replay_pending=bool(replay_pending),
                )
                pool = conn.execute("""SELECT decimal_sum(quantity_delta) quantity,
                    COALESCE(SUM(value_delta_minor),0) value_minor
                    FROM inventory_valuation_ledger WHERE product_id=? AND warehouse_id=?
                    AND event_type<>'تغییر روش ارزش‌گذاری'""",
                    (product_id, str(warehouse_id))).fetchone()
                pool_qty = Decimal(str(pool["quantity"] or "0"))
                pool_value = int(pool["value_minor"] or 0)
                physical_before_sale = Decimal(str(valuation_repair.get("physical_quantity") or "0"))
                if physical_before_sale > pool_qty:
                    raise InventoryError(
                        'ثبت خروج متوقف شد: ماندهٔ فیزیکی قبل از فروش {} است، اما دفتر بهای تمام‌شده فقط {} را پوشش می‌دهد. '
                        'اصلاح خودکار کامل نشد؛ منبع خرید و بهای تمام‌شدهٔ موجودی قدیمی را بررسی کنید.'.format(
                            physical_before_sale, pool_qty))
            if pool_qty <= 0 or qty > pool_qty:
                raise InventoryError("موجودی قابل ارزش‌گذاری برای این خروج کافی نیست؛ منبع یا بهای تمام‌شده نیازمند بررسی است.")
            if method == "FIFO":
                from .inventory_valuation import calculate_fifo_cost
                layer_rows = conn.execute("""SELECT v.source_id, decimal_sum(v.quantity_delta) quantity,
                    SUM(v.value_delta_minor) value_minor,
                    COALESCE(NULLIF(s.source_document_date,''), MIN(v.occurred_at)) first_at,
                    COALESCE(NULLIF(s.source_document_created_at,''), MIN(v.occurred_at)) tie_at
                    FROM inventory_valuation_ledger v
                    LEFT JOIN inventory_sources s ON s.id=v.source_id
                    WHERE v.product_id=? AND v.warehouse_id=?
                    AND v.event_type<>'تغییر روش ارزش‌گذاری' GROUP BY v.source_id
                    HAVING decimal_sum(v.quantity_delta)>0 ORDER BY first_at,tie_at,v.source_id""",
                    (product_id, str(warehouse_id))).fetchall()
                layers = []
                for item in layer_rows:
                    layer_qty = Decimal(str(item["quantity"] or "0"))
                    layer_value = int(item["value_minor"] or 0)
                    if layer_qty > 0 and layer_value <= 0:
                        raise InventoryError(
                            "لایهٔ FIFO موجودی {} در انبار {} بهای تمام‌شدهٔ معتبر ندارد؛ "
                            "ثبت فیزیکی فروش انجام شده و ارزش‌گذاری جداگانه در صف بررسی قرار می‌گیرد.".format(
                                str(item["source_id"] or "نامشخص"), str(warehouse_id)))
                    layers.append({"source_id": str(item["source_id"] or ""),
                                   "quantity": layer_qty,
                                   "unit_cost_minor": (Decimal(layer_value) / layer_qty if layer_qty else Decimal("0"))})
                calculated = calculate_fifo_cost(qty, layers)
                cost_minor = int(calculated["cost_minor"])
                unit_cost = Decimal(cost_minor) / qty
                fifo_allocations = list(calculated["allocations"])
                details = dict(details or {})
                details["fifo_allocations"] = [
                    {"source_id": item["source_id"], "quantity": str(item["quantity"]),
                     "unit_cost_minor": str(item["unit_cost_minor"]), "cost_minor": int(item["cost_minor"])}
                    for item in fifo_allocations
                ]
                if event_type == "فروش":
                    details["requested_source_id"] = str(source["id"])
            else:
                if pool_value <= 0:
                    raise InventoryError(
                        "موجودی دارای مقدار فیزیکی است، اما بهای تمام‌شدهٔ معتبر ندارد؛ "
                        "ثبت فیزیکی فروش انجام شده و ارزش‌گذاری جداگانه در صف بررسی قرار می‌گیرد.")
                unit_cost = Decimal(pool_value) / pool_qty
                cost_minor = int((qty * unit_cost).quantize(Decimal("1"), rounding=__import__("decimal").ROUND_HALF_UP))
            value_delta = -cost_minor
        else:
            qty = qty_delta
            source_cost = Decimal(str(source["unit_cost_minor"] or 0))
            # Unexplained positive stocktake/adjustment quantities are valued at
            # the product/warehouse moving average whenever one exists. If the
            # pool is empty, fall back only to a defensible source/purchase-line
            # cost; never append a zero-value quantity layer.
            if method != "FIFO" and pool_qty > 0 and pool_value > 0:
                unit_cost = Decimal(pool_value) / pool_qty
            else:
                unit_cost = source_cost
                if unit_cost <= 0:
                    unit_cost, _basis = self._legacy_purchase_unit_cost(source)
            if unit_cost <= 0:
                raise InventoryError(
                    "برای افزایش موجودی، بهای تمام‌شدهٔ معتبر پیدا نشد؛ ابتدا بهای منبع یا خرید اصلی را مشخص کنید.")
            value_delta = int((qty * unit_cost).quantize(Decimal("1"), rounding=__import__("decimal").ROUND_HALF_UP))
        if fifo_allocations is not None:
            # Persist one immutable ledger row per FIFO layer actually consumed.
            # This keeps subsequent FIFO calculations from consuming the same
            # old layer again just because the invoice selected another source.
            remaining_value = int(cost_minor)
            for index, allocation in enumerate(fifo_allocations):
                allocation_cost = int(allocation["cost_minor"])
                if index == len(fifo_allocations) - 1:
                    allocation_cost = remaining_value
                remaining_value -= allocation_cost
                row_details = dict(details or {})
                row_details["fifo_allocation_index"] = index
                row_details["fifo_layer_source_id"] = str(allocation["source_id"])
                conn.execute("""INSERT OR IGNORE INTO inventory_valuation_ledger(
                    id,event_key,product_id,warehouse_id,source_id,event_type,quantity_delta,
                    value_delta_minor,unit_cost_minor,occurred_at,actor_user_id,details_json
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (_id(), "{}:layer:{}".format(event_key, index), product_id, str(warehouse_id),
                     str(allocation["source_id"] or source["id"]), str(event_type),
                     str(-Decimal(str(allocation["quantity"]))), -allocation_cost,
                     str(allocation["unit_cost_minor"]), occurred_at or _now(), str(actor_user_id),
                     json.dumps(row_details, ensure_ascii=False)))
        else:
            conn.execute("""INSERT OR IGNORE INTO inventory_valuation_ledger(
                id,event_key,product_id,warehouse_id,source_id,event_type,quantity_delta,
                value_delta_minor,unit_cost_minor,occurred_at,actor_user_id,details_json
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (_id(), str(event_key), product_id, str(warehouse_id), str(source["id"]),
                 str(event_type), str(qty_delta), int(value_delta), str(unit_cost),
                 occurred_at or _now(), str(actor_user_id), json.dumps(details or {}, ensure_ascii=False)))
        return {"value_delta_minor": int(value_delta), "unit_cost_minor": str(unit_cost)}

    def _enqueue_valuation_event(self, conn, source, warehouse_id, quantity, event_key,
                                 actor_user_id, details, occurred_at, error):
        """Queue cost calculation without rolling back a valid physical movement.

        The physical inventory ledger and external-event idempotency marker have
        already been written by the caller.  This queue only tracks the derived
        cost-of-goods-sold entry, so a FIFO/value-layer problem cannot make the
        invoice's physical stock movement appear unposted.
        """
        product_id = str(source["product_id"] or "")
        if str(source["source_type"] or "") == "امانی":
            return False
        error_text = normalize_persian_display(str(error or "ارزش‌گذاری در صف پردازش قرار گرفت."))[:500]
        conn.execute("""INSERT OR IGNORE INTO inventory_valuation_outbox(
            event_key,source_id,product_id,warehouse_id,quantity,event_type,actor_user_id,
            details_json,occurred_at,status,attempts,last_error,created_at,processed_at
        ) VALUES(?,?,?,?,?,'فروش',?,?,?,'در انتظار ثبت',0,?,?,NULL)""",
            (str(event_key), str(source["id"]), product_id, str(warehouse_id),
             str(quantity), str(actor_user_id or "system"),
             json.dumps(details or {}, ensure_ascii=False), str(occurred_at or _now()),
             error_text, _now()))
        return True

    def _repair_missing_historical_sales_revision_valuations(self, actor_user_id="system"):
        """Append idempotent valuation reversals for proven historical sale revisions.

        Older builds could restore physical stock when a sale invoice was revised,
        but fail to append the matching reversal to the immutable valuation ledger.
        This recovery only acts when an immutable ``sales-revision`` external event
        proves which original sale ledger row was reversed. It mirrors existing
        valuation rows exactly and never invents cost for an unvalued sale.
        """
        repaired_rows = 0
        cancelled_outbox_events = 0
        skipped = []
        with self.database.transaction() as conn:
            revisions = conn.execute("""SELECT e.external_event_id,e.source_id,e.ledger_id,e.event_type,
                    e.created_at,l.quantity_delta,l.warehouse_id,l.actor_user_id,l.details_json
                FROM inventory_external_events e
                JOIN inventory_ledger l ON l.id=e.ledger_id
                WHERE e.external_event_id LIKE 'sales-revision:%'
                  AND e.event_type='اصلاح فاکتور فروش'
                ORDER BY e.created_at,e.external_event_id""").fetchall()
            for revision in revisions:
                event_key = str(revision["external_event_id"] or "")
                parts = event_key.split(":", 2)
                if len(parts) != 3 or not parts[1] or not parts[2]:
                    skipped.append({"event_id": event_key, "reason": "شناسه اصلاح قابل تجزیه نیست"})
                    continue
                revision_key, original_event_id = parts[1], parts[2]
                try:
                    details = json.loads(revision["details_json"] or "{}")
                except (TypeError, ValueError):
                    skipped.append({"event_id": event_key, "reason": "جزئیات اصلاح معتبر نیست"})
                    continue
                if str(details.get("original_external_event_id") or "") != original_event_id:
                    skipped.append({"event_id": event_key, "reason": "شناسه رویداد اصلی با جزئیات اصلاح همخوان نیست"})
                    continue
                original_map = conn.execute("""SELECT e.source_id,e.ledger_id,e.event_type,
                        l.event_type AS ledger_event_type,l.quantity_delta,l.warehouse_id
                    FROM inventory_external_events e
                    JOIN inventory_ledger l ON l.id=e.ledger_id
                    WHERE e.external_event_id=?""", (original_event_id,)).fetchone()
                if (not original_map or original_map["event_type"] != "فروش"
                        or original_map["ledger_event_type"] != "فروش"
                        or str(original_map["source_id"]) != str(revision["source_id"])
                        or str(details.get("reverses_ledger_id") or "") != str(original_map["ledger_id"])
                        or str(original_map["warehouse_id"]) != str(revision["warehouse_id"])
                        or Decimal(str(revision["quantity_delta"] or "0")) != -Decimal(str(original_map["quantity_delta"] or "0"))):
                    skipped.append({"event_id": event_key, "reason": "رابط برگشت فیزیکی با فروش اصلی قابل اثبات نیست"})
                    continue
                original_value_key = "sale:" + original_event_id
                valuation_rows = conn.execute("""SELECT * FROM inventory_valuation_ledger
                    WHERE event_key=? OR event_key LIKE ? ORDER BY occurred_at,id""",
                    (original_value_key, original_value_key + ":layer:%")).fetchall()
                # No original cost rows means there is nothing exact to reverse.
                # Do not fabricate a valuation adjustment in this case.
                for value_row in valuation_rows:
                    reversal_key = "sales-revision-valuation:{}:{}".format(
                        revision_key, str(value_row["event_key"]))
                    exists = conn.execute("SELECT 1 FROM inventory_valuation_ledger WHERE event_key=?",
                                          (reversal_key,)).fetchone()
                    if exists:
                        continue
                    reversal_details = {
                        "recovery_type": "verified_historical_sales_revision_valuation_reversal",
                        "revision_key": revision_key,
                        "revision_external_event_id": event_key,
                        "original_sale_external_event_id": original_event_id,
                        "reverses_valuation_event_key": str(value_row["event_key"]),
                        "reverses_valuation_row_id": str(value_row["id"]),
                        "reason": str(details.get("reason") or "تکمیل برگشت ارزش‌گذاری اصلاح تاریخی فاکتور فروش"),
                    }
                    conn.execute("""INSERT INTO inventory_valuation_ledger(
                        id,event_key,product_id,warehouse_id,source_id,event_type,quantity_delta,
                        value_delta_minor,unit_cost_minor,occurred_at,actor_user_id,details_json
                    ) VALUES(?,?,?,?,?,'برگشت ارزش‌گذاری در اصلاح فاکتور فروش',?,?,?,?,?,?)""",
                        (_id(), reversal_key, str(value_row["product_id"]),
                         str(value_row["warehouse_id"]), str(value_row["source_id"] or ""),
                         str(-Decimal(str(value_row["quantity_delta"] or "0"))),
                         -int(value_row["value_delta_minor"] or 0),
                         str(value_row["unit_cost_minor"] or "0"),
                         str(revision["created_at"] or _now()),
                         str(revision["actor_user_id"] or actor_user_id or "system"),
                         json.dumps(reversal_details, ensure_ascii=False)))
                    if conn.execute("SELECT changes()").fetchone()[0]:
                        repaired_rows += 1
                cursor = conn.execute("""UPDATE inventory_valuation_outbox
                    SET status='لغوشده با اصلاح فاکتور فروش',
                        last_error='رویداد فروش با اصلاح ثبت‌شدهٔ فاکتور برگشت داده شده است.',processed_at=?
                    WHERE event_key=? AND status='در انتظار ثبت'""",
                    (_now(), original_value_key))
                cancelled_outbox_events += max(0, int(cursor.rowcount or 0))
        return {"repaired_rows": repaired_rows,
                "cancelled_outbox_events": cancelled_outbox_events,
                "skipped": skipped}

    def sync_pending_valuation(self, actor_user_id="system", limit=500):
        """Retry cost valuation separately from physical stock posting.

        Requests are processed chronologically per product/warehouse. If one
        request cannot be costed, later requests for that same pool are deferred
        in this pass to preserve FIFO order, while unrelated pools can continue.
        """
        try:
            revision_recovery = self._repair_missing_historical_sales_revision_valuations(
                actor_user_id=actor_user_id)
            if revision_recovery.get("repaired_rows") or revision_recovery.get("cancelled_outbox_events"):
                logger.warning(
                    "area=inventory_valuation action=historical_revision_recovery "
                    "repaired_rows=%d cancelled_outbox_events=%d",
                    int(revision_recovery.get("repaired_rows", 0) or 0),
                    int(revision_recovery.get("cancelled_outbox_events", 0) or 0),
                )
            if revision_recovery.get("skipped"):
                logger.warning(
                    "area=inventory_valuation action=historical_revision_recovery_skipped count=%d",
                    len(revision_recovery["skipped"]),
                )
        except Exception as exc:
            # Diagnostic recovery must not break ordinary stock posting. Surface
            # the failure in the returned result and record a non-sensitive type.
            logger.error("area=inventory_valuation action=historical_revision_recovery_failed error_type=%s",
                         type(exc).__name__)
            revision_recovery = {"repaired_rows": 0, "cancelled_outbox_events": 0,
                                 "skipped": [], "error": normalize_persian_display(str(exc))[:500]}
        rows = self.database.connection.execute("""SELECT * FROM inventory_valuation_outbox
            WHERE status='در انتظار ثبت'
            ORDER BY product_id,warehouse_id,occurred_at,created_at,event_key LIMIT ?""",
            (max(1, int(limit or 500)),)).fetchall()
        processed, failed, blocked = 0, [], set()
        for event in rows:
            pool_key = (str(event["product_id"]), str(event["warehouse_id"]))
            if pool_key in blocked:
                continue
            message = ""
            with self.database.transaction() as conn:
                current = conn.execute("SELECT * FROM inventory_valuation_outbox WHERE event_key=?",
                                       (str(event["event_key"]),)).fetchone()
                if not current or current["status"] != "در انتظار ثبت":
                    continue
                conn.execute("SAVEPOINT valuation_replay")
                try:
                    source = conn.execute("SELECT * FROM inventory_sources WHERE id=?",
                                          (str(current["source_id"]),)).fetchone()
                    if not source:
                        raise InventoryError("منبع موجودی برای تکمیل ارزش‌گذاری پیدا نشد؛ گردش فیزیکی قبلاً ثبت شده است.")
                    if str(source["source_type"] or "") == "امانی":
                        raise InventoryError("موجودی امانی نباید وارد دفتر ارزش‌گذاری فروشگاه شود.")
                    details = json.loads(current["details_json"] or "{}")
                    quantity = Decimal(str(current["quantity"] or "0"))
                    if quantity <= 0:
                        raise InventoryError("مقدار رویداد ارزش‌گذاری معتبر نیست.")
                    self._record_owned_valuation_movement(
                        conn, source, current["warehouse_id"], -quantity,
                        str(current["event_type"] or "فروش"), str(current["event_key"]),
                        str(current["actor_user_id"] or actor_user_id or "system"), details,
                        occurred_at=str(current["occurred_at"] or _now()),
                        method_override=str(details.get("method") or "") or None,
                        replay_pending=True,
                    )
                    conn.execute("RELEASE SAVEPOINT valuation_replay")
                    conn.execute("""UPDATE inventory_valuation_outbox
                        SET status='ثبت‌شده',attempts=attempts+1,last_error='',processed_at=?
                        WHERE event_key=? AND status='در انتظار ثبت'""",
                        (_now(), str(current["event_key"])))
                    processed += 1
                except Exception as exc:
                    try:
                        conn.execute("ROLLBACK TO SAVEPOINT valuation_replay")
                        conn.execute("RELEASE SAVEPOINT valuation_replay")
                    except Exception:
                        pass
                    message = normalize_persian_display(str(exc))[:500]
                    conn.execute("""UPDATE inventory_valuation_outbox
                        SET attempts=attempts+1,last_error=?
                        WHERE event_key=? AND status='در انتظار ثبت'""",
                        (message, str(current["event_key"])))
                    blocked.add(pool_key)
                    failed.append({"event_key": str(current["event_key"]), "error": message})
        pending_count = self.database.connection.execute(
            "SELECT COUNT(*) FROM inventory_valuation_outbox WHERE status='در انتظار ثبت'"
        ).fetchone()[0]
        return {"processed": processed, "failed": failed, "pending": int(pending_count),
                "revision_recovery": revision_recovery}

    def list_pending_valuation_events(self, limit=200):
        """Return diagnostic details for cost issues without conflating them with stock sync."""
        rows = self.database.connection.execute("""SELECT event_key,source_id,product_id,
            warehouse_id,quantity,event_type,status,attempts,last_error,occurred_at,created_at
            FROM inventory_valuation_outbox WHERE status='در انتظار ثبت'
            ORDER BY created_at,event_key LIMIT ?""", (max(1, int(limit or 200)),)).fetchall()
        return [dict(row) for row in rows]

    def get_inventory_valuation_summary(self, product_id="", warehouse_id=""):
        """Return the immutable valuation ledger balance, excluding consignment stock."""
        sql = "SELECT product_id,warehouse_id,decimal_sum(quantity_delta) quantity, SUM(value_delta_minor) value_minor FROM inventory_valuation_ledger WHERE product_id<>'' AND event_type<>'تغییر روش ارزش‌گذاری'"
        args = []
        if product_id:
            sql += " AND product_id=?"; args.append(str(product_id))
        if warehouse_id:
            sql += " AND warehouse_id=?"; args.append(str(warehouse_id))
        sql += " GROUP BY product_id,warehouse_id ORDER BY product_id,warehouse_id"
        rows = self.database.connection.execute(sql, args).fetchall()
        return [{"product_id": r["product_id"], "warehouse_id": r["warehouse_id"],
                 "quantity": Decimal(str(r["quantity"] or "0")), "value_minor": int(r["value_minor"] or 0)} for r in rows]


    def get_inventory_valuation_reconciliation(self, product_id="", warehouse_id=""):
        """Read-only reconciliation between owned physical stock, valuation, and pending outbox.

        Consignment stock (امانی) is reported separately and excluded from owned
        valuation quantities and values so it cannot be mixed with GL 1141.
        """
        conn = self.database.connection
        pid = str(product_id or "").strip()
        wid = str(warehouse_id or "").strip()

        def _filters(product_expr, warehouse_expr):
            clauses, args = [], []
            if pid:
                clauses.append("{}=?".format(product_expr))
                args.append(pid)
            if wid:
                clauses.append("{}=?".format(warehouse_expr))
                args.append(wid)
            return clauses, args

        phys_clauses, phys_args = _filters("s.product_id", "l.warehouse_id")
        phys_where = (" WHERE " + " AND ".join(phys_clauses)) if phys_clauses else ""
        phys_rows = conn.execute(
            """SELECT s.product_id, l.warehouse_id,
                      COALESCE(s.source_type,'') AS source_type,
                      decimal_sum(l.quantity_delta) AS quantity
               FROM inventory_ledger l
               JOIN inventory_sources s ON s.id=l.source_id
               {}
               GROUP BY s.product_id, l.warehouse_id, COALESCE(s.source_type,'')""".format(phys_where),
            phys_args,
        ).fetchall()

        val_rows = self.get_inventory_valuation_summary(product_id=pid, warehouse_id=wid)

        out_clauses, out_args = _filters("product_id", "warehouse_id")
        out_clauses.insert(0, "status='در انتظار ثبت'")
        out_rows = conn.execute(
            """SELECT product_id, warehouse_id,
                      COUNT(*) AS pending_count,
                      decimal_sum(quantity) AS pending_quantity
               FROM inventory_valuation_outbox
               WHERE {}
               GROUP BY product_id, warehouse_id""".format(" AND ".join(out_clauses)),
            out_args,
        ).fetchall()

        buckets = {}

        def _bucket(p_id, w_id):
            key = (str(p_id or ""), str(w_id or ""))
            if key not in buckets:
                buckets[key] = {
                    "product_id": key[0],
                    "warehouse_id": key[1],
                    "physical_owned_quantity": Decimal("0"),
                    "physical_consignment_quantity": Decimal("0"),
                    "valuation_quantity": Decimal("0"),
                    "valuation_value_minor": 0,
                    "pending_outbox_count": 0,
                    "pending_outbox_quantity": Decimal("0"),
                }
            return buckets[key]

        for row in phys_rows:
            entry = _bucket(row["product_id"], row["warehouse_id"])
            quantity = Decimal(str(row["quantity"] or "0"))
            if str(row["source_type"] or "") == "امانی":
                entry["physical_consignment_quantity"] += quantity
            else:
                entry["physical_owned_quantity"] += quantity

        for row in val_rows:
            entry = _bucket(row["product_id"], row["warehouse_id"])
            entry["valuation_quantity"] += Decimal(str(row["quantity"] or "0"))
            entry["valuation_value_minor"] += int(row["value_minor"] or 0)

        for row in out_rows:
            entry = _bucket(row["product_id"], row["warehouse_id"])
            entry["pending_outbox_count"] += int(row["pending_count"] or 0)
            entry["pending_outbox_quantity"] += Decimal(str(row["pending_quantity"] or "0"))

        rows = []
        total_owned = Decimal("0")
        total_consignment = Decimal("0")
        total_valuation_quantity = Decimal("0")
        total_valuation_value_minor = 0
        total_pending_count = 0
        total_pending_quantity = Decimal("0")

        for key in sorted(buckets):
            entry = buckets[key]
            difference = entry["physical_owned_quantity"] - entry["valuation_quantity"]
            entry["quantity_difference"] = difference
            entry["physical_matches_valuation"] = (difference == 0)
            entry["valuation_queue_clear"] = (entry["pending_outbox_count"] == 0)
            entry["fully_reconciled"] = (
                entry["physical_matches_valuation"] and entry["valuation_queue_clear"]
            )
            rows.append(entry)
            total_owned += entry["physical_owned_quantity"]
            total_consignment += entry["physical_consignment_quantity"]
            total_valuation_quantity += entry["valuation_quantity"]
            total_valuation_value_minor += entry["valuation_value_minor"]
            total_pending_count += entry["pending_outbox_count"]
            total_pending_quantity += entry["pending_outbox_quantity"]

        total_difference = total_owned - total_valuation_quantity
        all_rows_match = all(row["physical_matches_valuation"] for row in rows)
        queue_clear = total_pending_count == 0
        return {
            "rows": rows,
            "totals": {
                "physical_owned_quantity": total_owned,
                "physical_consignment_quantity": total_consignment,
                "valuation_quantity": total_valuation_quantity,
                "valuation_value_minor": total_valuation_value_minor,
                "quantity_difference": total_difference,
                "pending_outbox_count": total_pending_count,
                "pending_outbox_quantity": total_pending_quantity,
                "physical_matches_valuation": all_rows_match,
                "valuation_queue_clear": queue_clear,
                "fully_reconciled": all_rows_match and queue_clear,
            },
        }

    def refresh_source_document_dates(self, consignment_database=None, purchase_database=None):
        """One-time enrich legacy source rows with their original document date/time.

        Source rows are immutable snapshots. Schema v8 permits only a blank-to-
        value enrichment for these two newly introduced metadata fields; once
        populated, later calls cannot alter them.
        """
        updated = 0
        with self.database.transaction() as conn:
            if consignment_database is not None:
                source_conn = getattr(consignment_database, "connection", consignment_database)
                try:
                    receipts = source_conn.execute(
                        "SELECT id,gregorian_date,created_at FROM consignments WHERE status='تأییدشده'"
                    ).fetchall()
                except Exception:
                    receipts = ()
                for receipt in receipts:
                    cursor = conn.execute("""UPDATE inventory_sources
                        SET source_document_date=CASE WHEN source_document_date='' THEN ? ELSE source_document_date END,
                            source_document_created_at=CASE WHEN source_document_created_at='' THEN ? ELSE source_document_created_at END
                        WHERE consignment_id=? AND (source_document_date='' OR source_document_created_at='')""",
                        (str(receipt["gregorian_date"] or ""), str(receipt["created_at"] or ""), str(receipt["id"])))
                    updated += max(0, int(cursor.rowcount))
            if purchase_database is not None:
                source_conn = getattr(purchase_database, "connection", purchase_database)
                try:
                    invoices = source_conn.execute(
                        "SELECT id,gregorian_date,created_at FROM purchase_invoices WHERE status='تأییدشده'"
                    ).fetchall()
                except Exception:
                    invoices = ()
                for invoice in invoices:
                    cursor = conn.execute("""UPDATE inventory_sources
                        SET source_document_date=CASE WHEN source_document_date='' THEN ? ELSE source_document_date END,
                            source_document_created_at=CASE WHEN source_document_created_at='' THEN ? ELSE source_document_created_at END
                        WHERE source_type='خرید' AND source_document_id=?
                          AND (source_document_date='' OR source_document_created_at='')""",
                        (str(invoice["gregorian_date"] or ""), str(invoice["created_at"] or ""), str(invoice["id"])))
                    updated += max(0, int(cursor.rowcount))
        return updated

    def set_legacy_source_commission_contract(self, source_id, commission_mode, commission_value,
                                              actor_user_id, reason="تعیین قرارداد برای منبع قدیمی"):
        """Append a controlled immutable contract to a legacy consignment source."""
        mode = str(commission_mode or "").strip()
        if mode not in ("درصد از فروش خالص", "مبلغ ثابت به‌ازای واحد", "قیمت توافقی صاحب بار"):
            raise InventoryError("روش قرارداد حق‌العمل معتبر نیست.")
        try:
            value = Decimal(str(commission_value).replace(",", "").strip())
        except Exception:
            raise InventoryError("نرخ/مبلغ قرارداد حق‌العمل معتبر نیست.")
        if not value.is_finite() or value <= 0 or (mode == "درصد از فروش خالص" and value > 100):
            raise InventoryError("نرخ/مبلغ قرارداد حق‌العمل خارج از محدوده مجاز است.")
        reason = normalize_persian_display(reason or "").strip()
        if len(reason) < 5:
            raise InventoryError("علت ثبت یا اصلاح قرارداد باید حداقل پنج نویسه داشته باشد.")
        with self.database.transaction() as conn:
            source = conn.execute("SELECT * FROM inventory_sources WHERE id=? AND source_status='فعال'", (str(source_id),)).fetchone()
            if not source or source["source_type"] != "امانی":
                raise InventoryError("منبع امانی فعال برای ثبت قرارداد پیدا نشد.")
            existing = conn.execute("SELECT id FROM inventory_source_commission_contracts WHERE source_id=? LIMIT 1", (str(source_id),)).fetchone()
            if existing:
                raise InventoryError("برای این منبع قبلاً الحاقیه قرارداد ثبت شده است؛ تغییر شرایط باید از مسیر اصلاح رسمی قرارداد انجام شود.")
            conn.execute("""INSERT INTO inventory_source_commission_contracts(
                id,source_id,commission_mode,commission_value,commission_unit_name,
                commission_factor_to_base,created_at,actor_user_id,reason
            ) VALUES(?,?,?,?,?,?,?,?,?)""",
                (_id(), str(source_id), mode, format(value.normalize(), "f"), source["base_unit_name"],
                 "1", _now(), str(actor_user_id), reason))
        return True

    def import_confirmed_consignments(self, consignment_database, actor_user_id="system"):
        """Import confirmed receipt lines incrementally in bounded write batches.

        Older code opened a write transaction and performed an existence query for
        every single line on every dashboard load.  This version reads the source
        rows once and checks/inserts up to 300 lines per target transaction.  The
        stable source_line_id constraint remains the final duplicate guard.
        """
        source_conn = (consignment_database.connection
                       if hasattr(consignment_database, "connection") else consignment_database)
        source_rows = source_conn.execute(
            """SELECT c.id AS receipt_id, c.document_no AS receipt_document_no,
                      c.owner_party_id AS receipt_owner_party_id,
                      c.owner_name_snapshot AS receipt_owner_name,
                      c.warehouse_id AS receipt_warehouse_id,
                      c.warehouse_name_snapshot AS receipt_warehouse_name,
                      c.gregorian_date AS receipt_date, c.created_at AS receipt_created_at,
                      l.*
               FROM consignments c
               JOIN consignment_lines l ON l.consignment_id=c.id
               WHERE c.status='تأییدشده'
               ORDER BY c.confirmed_at,c.id,l.line_no,l.rowid"""
        ).fetchall()
        if not source_rows:
            return 0

        imported = 0
        batch_size = 300  # Safely below SQLite's common 999 bind-parameter limit.
        for offset in range(0, len(source_rows), batch_size):
            batch = source_rows[offset:offset + batch_size]
            line_ids = [str(row["id"]) for row in batch]
            placeholders = ",".join("?" for _ in line_ids)
            with self.database.transaction() as conn:
                existing_rows = conn.execute(
                    "SELECT source_line_id,id,source_document_date,source_document_created_at "
                    "FROM inventory_sources WHERE source_line_id IN ({})".format(placeholders),
                    line_ids,
                ).fetchall()
                existing = {str(row["source_line_id"]): row for row in existing_rows}
                batch_now = _now()
                for line in batch:
                    line_id = str(line["id"])
                    existing_source = existing.get(line_id)
                    if existing_source:
                        # Historical rows are enriched only when the original
                        # document date/time is missing.  A completed snapshot is
                        # never rewritten and no-op UPDATEs are avoided entirely.
                        if not existing_source["source_document_date"] or not existing_source["source_document_created_at"]:
                            conn.execute(
                                """UPDATE inventory_sources
                                   SET source_document_date=CASE WHEN source_document_date='' THEN ? ELSE source_document_date END,
                                       source_document_created_at=CASE WHEN source_document_created_at='' THEN ? ELSE source_document_created_at END
                                   WHERE id=?""",
                                (str(line["receipt_date"] or ""),
                                 str(line["receipt_created_at"] or ""),
                                 str(existing_source["id"])),
                            )
                        continue

                    # The batch existence query ran after BEGIN IMMEDIATE, so
                    # concurrent writers cannot insert a duplicate until this
                    # bounded batch has committed.  The UNIQUE source_line_id
                    # constraint remains the final integrity safeguard.
                    source_id = _id()
                    line_columns = set(line.keys())
                    commission_mode = line["commission_mode"] if "commission_mode" in line_columns else "بدون قرارداد"
                    commission_value = line["commission_value"] if "commission_value" in line_columns else ""
                    commission_unit_id = line["commission_unit_id"] if "commission_unit_id" in line_columns else ""
                    commission_unit_name = line["commission_unit_name_snapshot"] if "commission_unit_name_snapshot" in line_columns else ""
                    commission_factor = line["commission_factor_to_base_snapshot"] if "commission_factor_to_base_snapshot" in line_columns else ""
                    conn.execute("""INSERT INTO inventory_sources(
                        id,source_line_id,consignment_id,consignment_no,owner_party_id,owner_name,
                        product_id,product_code,product_name,cargo_mark,grade,warehouse_id,warehouse_name,
                        base_unit_id,base_unit_name,opening_quantity,created_at,source_status,
                        commission_mode,commission_value,commission_unit_id,commission_unit_name,commission_factor_to_base,
                        source_document_date,source_document_created_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'فعال',?,?,?,?,?,?,?)""",
                        (source_id,line_id,line["receipt_id"],line["receipt_document_no"],
                         line["receipt_owner_party_id"],line["receipt_owner_name"],
                         line["product_id"],line["product_code_snapshot"],line["product_name_snapshot"],
                         line["cargo_mark"],line["grade"],line["receipt_warehouse_id"],line["receipt_warehouse_name"],
                         line["base_unit_id"],line["base_unit_name_snapshot"],line["base_quantity"],batch_now,
                         commission_mode,commission_value,commission_unit_id,commission_unit_name,commission_factor,
                         line["receipt_date"],line["receipt_created_at"]))
                    conn.execute("""INSERT INTO inventory_ledger(
                        id,source_id,warehouse_id,warehouse_name,document_id,event_type,
                        quantity_delta,occurred_at,actor_user_id,details_json
                    ) VALUES(?,?,?,?,NULL,'ورود از محموله',?,?,?,?)""",
                        (_id(),source_id,line["receipt_warehouse_id"],line["receipt_warehouse_name"],
                         str(Decimal(line["base_quantity"])),batch_now,str(actor_user_id),
                         json.dumps({"consignment_no":line["receipt_document_no"],
                                     "source_line_id":line_id},ensure_ascii=False)))
                    imported += 1
        return imported

    def _state_balance(self, conn, source_id, warehouse_id, stock_state="قابل برداشت"):
        rows = conn.execute("SELECT quantity_delta FROM inventory_ledger WHERE source_id=? AND warehouse_id=? AND stock_state=?",
                            (str(source_id), str(warehouse_id), str(stock_state))).fetchall()
        return sum((Decimal(str(row["quantity_delta"])) for row in rows), Decimal("0"))

    def _balance(self, conn, source_id, warehouse_id):
        return self._state_balance(conn, source_id, warehouse_id, "قابل برداشت")

    @staticmethod
    def _document_line(conn, document_id, source, warehouse_id, warehouse_name,
                       book_quantity, variance_quantity, stock_state="قابل برداشت",
                       counted_quantity=None, details=None):
        conn.execute("""INSERT INTO inventory_document_lines(
            id,document_id,source_id,warehouse_id,warehouse_name,base_unit_name,
            book_quantity,counted_quantity,variance_quantity,stock_state,details_json
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (_id(), str(document_id), str(source["id"]), str(warehouse_id),
             str(warehouse_name), str(source["base_unit_name"]), str(book_quantity),
             None if counted_quantity is None else str(counted_quantity),
             str(variance_quantity), str(stock_state),
             json.dumps(details or {}, ensure_ascii=False)))

    def cancel_consignment_stock(self, consignment_id, actor_user_id, reason):
        """Reverse untouched imported stock; block cancellation after any downstream movement."""
        reason = normalize_persian_display(reason or "").strip()
        with self.database.transaction() as conn:
            sources = conn.execute("SELECT * FROM inventory_sources WHERE consignment_id=? AND source_status='فعال'",
                                   (str(consignment_id),)).fetchall()
            if not sources:
                return 0
            all_events = {}
            for source in sources:
                events = conn.execute("SELECT * FROM inventory_ledger WHERE source_id=? ORDER BY occurred_at,id",
                                      (source["id"],)).fetchall()
                if any(event["event_type"] != "ورود از محموله" for event in events):
                    raise InventoryError(
                        "این محموله قبلاً در عملیات انبار استفاده شده است؛ ابتدا باید گردش‌های بعدی از مسیر اسناد اصلاحی تعیین تکلیف شوند. لغو عادی مجاز نیست."
                    )
                all_events[source["id"]] = events
            doc_id, doc_no, now = self._new_document(
                conn, "تعدیل", actor_user_id,
                "ابطال ورود محموله {} | {}".format(sources[0]["consignment_no"], reason))
            for source in sources:
                events = all_events[source["id"]]
                for event in events:
                    original = Decimal(str(event["quantity_delta"]))
                    reverse_qty = -original
                    conn.execute("""INSERT INTO inventory_ledger(
                        id,source_id,warehouse_id,warehouse_name,document_id,event_type,
                        quantity_delta,stock_state,occurred_at,actor_user_id,details_json
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                        (_id(), source["id"], event["warehouse_id"], event["warehouse_name"],
                         doc_id, "ابطال ورود محموله", str(reverse_qty), event["stock_state"],
                         now, str(actor_user_id), json.dumps({
                             "document_no": doc_no, "reason": reason,
                             "reverses_ledger_id": event["id"],
                             "consignment_no": source["consignment_no"],
                         }, ensure_ascii=False)))
                    self._document_line(conn, doc_id, source, event["warehouse_id"],
                                        event["warehouse_name"], original, reverse_qty,
                                        event["stock_state"], details={"reversal_of": event["id"]})
                conn.execute("UPDATE inventory_sources SET source_status='باطل‌شده' WHERE id=?",
                             (source["id"],))
            return len(sources)

    def cancel_purchase_stock(self, purchase_id, actor_user_id, reason, revision_key):
        """Reverse an untouched confirmed purchase receipt before a controlled invoice revision."""
        reason = normalize_persian_display(reason or "").strip()
        if len(reason) < 5:
            raise InventoryError("علت اصلاح فاکتور خرید باید حداقل پنج نویسه باشد.")
        purchase_id = str(purchase_id)
        revision_key = str(revision_key or "").strip()
        if not revision_key:
            raise InventoryError("شناسه اصلاح فاکتور خرید الزامی است.")
        with self.database.transaction() as conn:
            # Include inactive historical source IDs too: after a crash during a
            # revision/removal, an old pending valuation request must never be
            # replayed against a source that is no longer active.
            all_source_ids = [str(row[0]) for row in conn.execute(
                "SELECT id FROM inventory_sources WHERE source_type='خرید' AND source_document_id=?",
                (purchase_id,),
            ).fetchall()]
            sources = conn.execute(
                "SELECT * FROM inventory_sources WHERE source_type='خرید' AND source_document_id=? AND source_status='فعال'",
                (purchase_id,),
            ).fetchall()
            if not sources:
                if all_source_ids:
                    placeholders = ",".join("?" for _ in all_source_ids)
                    label = "حذف فاکتور خرید" if revision_key.startswith("delete-unpaid:") else "اصلاح فاکتور خرید"
                    conn.execute(
                        "UPDATE inventory_valuation_outbox SET status=?,last_error=?,processed_at=? "
                        "WHERE source_id IN ({}) AND status='در انتظار ثبت'".format(placeholders),
                        (("لغوشده با " + label), "درخواست ارزش‌گذاری منبع غیرفعال شد.", _now(), *all_source_ids),
                    )
                return 0
            all_events = {}
            for source in sources:
                events = conn.execute(
                    "SELECT * FROM inventory_ledger WHERE source_id=? ORDER BY occurred_at,id",
                    (source["id"],),
                ).fetchall()
                if any(event["event_type"] != "ورود از خرید" for event in events):
                    raise InventoryError(
                        "موجودی این فاکتور خرید در عملیات بعدی استفاده شده است؛ ویرایش مستقیم ممکن نیست. "
                        "ابتدا گردش‌های وابسته را از مسیر اسناد اصلاحی تعیین تکلیف کنید."
                    )
                all_events[str(source["id"])] = events
            doc_id, doc_no, now = self._new_document(
                conn, "تعدیل", actor_user_id,
                "اصلاح فاکتور خرید {} | {}".format(purchase_id, reason),
            )
            for source in sources:
                reversal_key = "purchase-revision:{}:{}".format(revision_key, source["id"])
                if conn.execute("SELECT 1 FROM inventory_external_events WHERE external_event_id=?", (reversal_key,)).fetchone():
                    continue
                events = all_events[str(source["id"])]
                for event in events:
                    original = Decimal(str(event["quantity_delta"]))
                    reverse_qty = -original
                    ledger_id = _id()
                    details = {
                        "revision_key": revision_key, "reason": reason,
                        "purchase_source_document_id": purchase_id,
                        "reverses_ledger_id": event["id"], "purchase_document_no": source["source_document_no"],
                    }
                    conn.execute("""INSERT INTO inventory_ledger(
                        id,source_id,warehouse_id,warehouse_name,document_id,event_type,quantity_delta,
                        stock_state,occurred_at,actor_user_id,details_json
                    ) VALUES(?,?,?,?,?,'اصلاح ورود خرید',?,'قابل برداشت',?,?,?)""",
                        (ledger_id, source["id"], event["warehouse_id"], event["warehouse_name"],
                         doc_id, str(reverse_qty), now, str(actor_user_id),
                         json.dumps(details, ensure_ascii=False)))
                    self._document_line(conn, doc_id, source, event["warehouse_id"], event["warehouse_name"],
                                        original, reverse_qty, "قابل برداشت", details={"reversal_of": event["id"]})
                # Unique, immutable marker makes the cross-database reversal idempotent.
                marker_ledger_id = conn.execute(
                    "SELECT id FROM inventory_ledger WHERE source_id=? AND document_id=? ORDER BY occurred_at,id LIMIT 1",
                    (source["id"], doc_id),
                ).fetchone()[0]
                conn.execute("INSERT INTO inventory_external_events(external_event_id,source_id,ledger_id,event_type,created_at) VALUES(?,?,?,?,?)",
                             (reversal_key, source["id"], marker_ledger_id, "اصلاح ورود خرید", now))

                # The purchase may already have contributed one or more immutable
                # cost layers (including a legacy-cost repair).  Reverse every
                # layer tied to this untouched source instead of deleting history.
                valuation_rows = conn.execute(
                    "SELECT * FROM inventory_valuation_ledger WHERE source_id=? ORDER BY occurred_at,id",
                    (str(source["id"]),),
                ).fetchall()
                for valuation_row in valuation_rows:
                    valuation_reversal_key = "purchase-revision-valuation:{}:{}".format(
                        revision_key, valuation_row["event_key"])
                    if conn.execute(
                            "SELECT 1 FROM inventory_valuation_ledger WHERE event_key=?",
                            (valuation_reversal_key,)).fetchone():
                        continue
                    reversal_details = {
                        "revision_key": revision_key, "reason": reason,
                        "purchase_source_document_id": purchase_id,
                        "purchase_source_id": str(source["id"]),
                        "reverses_valuation_event_key": str(valuation_row["event_key"]),
                        "reverses_valuation_row_id": str(valuation_row["id"]),
                    }
                    conn.execute("""INSERT INTO inventory_valuation_ledger(
                        id,event_key,product_id,warehouse_id,source_id,event_type,quantity_delta,
                        value_delta_minor,unit_cost_minor,occurred_at,actor_user_id,details_json
                    ) VALUES(?,?,?,?,?,'برگشت ارزش‌گذاری در حذف فاکتور خرید',?,?,?,?,?,?)""",
                        (_id(), valuation_reversal_key, str(valuation_row["product_id"]),
                         str(valuation_row["warehouse_id"]), str(valuation_row["source_id"] or ""),
                         str(-Decimal(str(valuation_row["quantity_delta"] or "0"))),
                         -int(valuation_row["value_delta_minor"] or 0),
                         str(valuation_row["unit_cost_minor"] or "0"), now, str(actor_user_id),
                         json.dumps(reversal_details, ensure_ascii=False)))
                conn.execute("UPDATE inventory_sources SET source_status='باطل‌شده' WHERE id=?", (source["id"],))
            if all_source_ids:
                placeholders = ",".join("?" for _ in all_source_ids)
                label = "حذف فاکتور خرید" if revision_key.startswith("delete-unpaid:") else "اصلاح فاکتور خرید"
                conn.execute(
                    "UPDATE inventory_valuation_outbox SET status=?,last_error=?,processed_at=? "
                    "WHERE source_id IN ({}) AND status='در انتظار ثبت'".format(placeholders),
                    (("لغوشده با " + label), "درخواست ارزش‌گذاری نسخهٔ قبلی فاکتور لغو شد.", _now(), *all_source_ids),
                )
            return len(sources)

    def reverse_sales_invoice_stock(self, invoice_id, events, actor_user_id, reason, revision_key):
        """Restore the exact source quantities consumed by one sale before editing that invoice."""
        reason = normalize_persian_display(reason or "").strip()
        if len(reason) < 5:
            raise InventoryError("علت اصلاح فاکتور فروش باید حداقل پنج نویسه باشد.")
        revision_key = str(revision_key or "").strip()
        if not revision_key:
            raise InventoryError("شناسه اصلاح فاکتور فروش الزامی است.")
        events = list(events or ())
        if not events:
            raise InventoryError("رویدادهای خروج موجودی فاکتور فروش پیدا نشدند.")
        prepared = []
        with self.database.transaction() as conn:
            for event in events:
                event_id = str(event["id"])
                payload = json.loads(event["payload_json"] or "{}")
                mapping = conn.execute(
                    "SELECT ledger_id,source_id FROM inventory_external_events WHERE external_event_id=?",
                    (event_id,),
                ).fetchone()
                if not mapping:
                    raise InventoryError("خروج موجودی یکی از ردیف‌های فاکتور هنوز در دفتر انبار ثبت نشده است.")
                original = conn.execute("SELECT * FROM inventory_ledger WHERE id=?", (mapping["ledger_id"],)).fetchone()
                if not original or original["event_type"] != "فروش":
                    raise InventoryError("ردیف گردش متناظر با فاکتور فروش معتبر نیست.")
                source = conn.execute("SELECT * FROM inventory_sources WHERE id=?", (mapping["source_id"],)).fetchone()
                if not source or source["source_status"] != "فعال":
                    raise InventoryError("منبع موجودی یکی از ردیف‌های فروش دیگر فعال نیست.")
                reversal_key = "sales-revision:{}:{}".format(revision_key, event_id)
                # The service and inventory databases cannot share one SQL transaction.
                # Check by original event ID, not merely the current attempt ID, so a
                # retry after a process interruption cannot restore the same sale twice.
                if conn.execute(
                    "SELECT 1 FROM inventory_external_events WHERE external_event_id LIKE ? LIMIT 1",
                    ("sales-revision:%:" + event_id,),
                ).fetchone():
                    continue
                quantity = -Decimal(str(original["quantity_delta"]))
                if quantity <= 0:
                    raise InventoryError("مقدار خروج ثبت‌شده برای اصلاح فاکتور معتبر نیست.")
                prepared.append((event_id, reversal_key, source, original, quantity, payload))
            if not prepared:
                return 0
            doc_id, doc_no, now = self._new_document(
                conn, "تعدیل", actor_user_id,
                "اصلاح فاکتور فروش {} | {}".format(str(invoice_id), reason),
            )
            for event_id, reversal_key, source, original, quantity, payload in prepared:
                ledger_id = _id()
                details = {
                    "revision_key": revision_key, "reason": reason, "sales_invoice_id": str(invoice_id),
                    "sales_no": str(payload.get("sales_no") or ""), "reverses_ledger_id": original["id"],
                    "sales_line_id": str(payload.get("sales_line_id") or ""),
                    "original_external_event_id": event_id,
                }
                balance_before = self._balance(conn, source["id"], original["warehouse_id"])
                conn.execute("""INSERT INTO inventory_ledger(
                    id,source_id,warehouse_id,warehouse_name,document_id,event_type,quantity_delta,
                    stock_state,occurred_at,actor_user_id,details_json
                ) VALUES(?,?,?,?,?,'اصلاح فاکتور فروش',?,'قابل برداشت',?,?,?)""",
                    (ledger_id, source["id"], original["warehouse_id"], original["warehouse_name"],
                     doc_id, str(quantity), now, str(actor_user_id), json.dumps(details, ensure_ascii=False)))
                self._document_line(conn, doc_id, source, original["warehouse_id"], original["warehouse_name"],
                                    balance_before, quantity, "قابل برداشت", details=details)
                conn.execute("INSERT INTO inventory_external_events(external_event_id,source_id,ledger_id,event_type,created_at) VALUES(?,?,?,?,?)",
                             (reversal_key, source["id"], ledger_id, "اصلاح فاکتور فروش", now))
                # If the old sale's cost calculation was waiting in the separate
                # valuation queue, it no longer describes the active invoice
                # version. Cancel it so a later retry cannot debit cost for a sale
                # that has been reversed during this revision.
                conn.execute("""UPDATE inventory_valuation_outbox
                    SET status='لغوشده با اصلاح فاکتور فروش',last_error=?,processed_at=?
                    WHERE event_key=? AND status='در انتظار ثبت'""",
                    ("لغو ارزش‌گذاری نسخهٔ قبلی فاکتور: " + reason, now, "sale:" + event_id))

                # Append compensating valuation rows for any cost already posted
                # for the original sale. The historical ledger is immutable; do
                # not edit/delete old FIFO layers. Reversing exact rows preserves
                # their source allocations, quantities, and minor-unit amounts.
                valuation_rows = conn.execute("""SELECT * FROM inventory_valuation_ledger
                    WHERE event_key=? OR event_key LIKE ? ORDER BY occurred_at,id""",
                    ("sale:" + event_id, "sale:" + event_id + ":layer:%")).fetchall()
                for valuation_row in valuation_rows:
                    reverse_valuation_key = "sales-revision-valuation:{}:{}".format(
                        revision_key, str(valuation_row["event_key"]))
                    if conn.execute("SELECT 1 FROM inventory_valuation_ledger WHERE event_key=?",
                                    (reverse_valuation_key,)).fetchone():
                        continue
                    valuation_details = {
                        "revision_key": revision_key,
                        "reason": reason,
                        "sales_invoice_id": str(invoice_id),
                        "sales_no": str(payload.get("sales_no") or ""),
                        "reverses_valuation_event_key": str(valuation_row["event_key"]),
                        "reverses_valuation_row_id": str(valuation_row["id"]),
                    }
                    conn.execute("""INSERT INTO inventory_valuation_ledger(
                        id,event_key,product_id,warehouse_id,source_id,event_type,quantity_delta,
                        value_delta_minor,unit_cost_minor,occurred_at,actor_user_id,details_json
                    ) VALUES(?,?,?,?,?,'برگشت ارزش‌گذاری در اصلاح فاکتور فروش',?,?,?,?,?,?)""",
                        (_id(), reverse_valuation_key, str(valuation_row["product_id"]),
                         str(valuation_row["warehouse_id"]), str(valuation_row["source_id"] or ""),
                         str(-Decimal(str(valuation_row["quantity_delta"] or "0"))),
                         -int(valuation_row["value_delta_minor"] or 0),
                         str(valuation_row["unit_cost_minor"] or "0"), now, str(actor_user_id),
                         json.dumps(valuation_details, ensure_ascii=False)))
            return len(prepared)

    def release_quarantine(self, source_id, warehouse_id, warehouse_name, quantity,
                           actor_user_id, reason):
        qty = _qty(quantity)
        reason = normalize_persian_display(reason or "").strip()
        if len(reason) < 5:
            raise InventoryError("علت آزادسازی از قرنطینه را وارد کنید.")
        with self.database.transaction() as conn:
            source = conn.execute("SELECT * FROM inventory_sources WHERE id=? AND source_status='فعال'",
                                  (str(source_id),)).fetchone()
            if not source:
                raise InventoryError("ردیف موجودی فعال پیدا نشد.")
            quarantined = self._state_balance(conn, source_id, warehouse_id, "قرنطینه")
            if qty > quarantined:
                raise InventoryError("مقدار آزادسازی از موجودی قرنطینه بیشتر است.")
            doc_id, doc_no, now = self._new_document(conn, "تعدیل", actor_user_id,
                                                      "آزادسازی از قرنطینه: " + reason)
            details_obj = {"document_no": doc_no, "reason": reason}
            if str(source["source_type"] or "") != "امانی":
                physical_total = conn.execute("""SELECT COALESCE(decimal_sum(l.quantity_delta),'0') quantity
                    FROM inventory_ledger l JOIN inventory_sources s ON s.id=l.source_id
                    WHERE s.product_id=? AND s.source_status='فعال'
                      AND COALESCE(s.source_type,'')<>'امانی' AND l.warehouse_id=?
                      AND l.stock_state IN ('قابل برداشت','قرنطینه')""",
                    (str(source["product_id"]), str(warehouse_id))).fetchone()
                valued_total = conn.execute("""SELECT COALESCE(decimal_sum(quantity_delta),'0') quantity
                    FROM inventory_valuation_ledger WHERE product_id=? AND warehouse_id=?
                      AND event_type<>'تغییر روش ارزش‌گذاری'""",
                    (str(source["product_id"]), str(warehouse_id))).fetchone()
                physical_qty = Decimal(str(physical_total["quantity"] or "0"))
                valued_qty = Decimal(str(valued_total["quantity"] or "0"))
                gap = physical_qty - valued_qty
                if gap > 0:
                    repair_details = dict(details_obj, repair_type="quarantine_release_missing_valuation",
                                          physical_quantity=str(physical_qty), valuation_quantity=str(valued_qty),
                                          repaired_quantity=str(gap))
                    self._record_owned_valuation_movement(
                        conn, source, warehouse_id, gap, "تعدیل مثبت",
                        "quarantine-release-legacy-valuation:" + str(doc_id), actor_user_id,
                        repair_details, now)
            details = json.dumps(details_obj, ensure_ascii=False)
            for state, delta, event in (("قرنطینه", -qty, "خروج از قرنطینه"),
                                        ("قابل برداشت", qty, "آزادسازی از قرنطینه")):
                conn.execute("""INSERT INTO inventory_ledger(
                    id,source_id,warehouse_id,warehouse_name,document_id,event_type,
                    quantity_delta,stock_state,occurred_at,actor_user_id,details_json
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                    (_id(), str(source_id), str(warehouse_id), str(warehouse_name), doc_id,
                     event, str(delta), state, now, str(actor_user_id), details))
                self._document_line(conn, doc_id, source, warehouse_id, warehouse_name,
                                    Decimal("0"), delta, state, details={"reason": reason})
        return {"id": doc_id, "document_no": doc_no, "quantity": qty}

    def stocktake(self, source_id, warehouse_id, warehouse_name, counted_quantity,
                  actor_user_id, reason):
        raw = to_standard_digits(str(counted_quantity)).replace("٬", "").replace(",", "").strip()
        try:
            counted = Decimal(raw)
        except Exception:
            raise InventoryError("مقدار شمارش‌شده معتبر نیست.")
        if not counted.is_finite() or counted < 0:
            raise InventoryError("مقدار شمارش‌شده نمی‌تواند منفی باشد.")
        reason = normalize_persian_display(reason or "").strip()
        if len(reason) < 5:
            raise InventoryError("علت انبارگردانی را وارد کنید.")
        with self.database.transaction() as conn:
            source = conn.execute("SELECT * FROM inventory_sources WHERE id=? AND source_status='فعال'",
                                  (str(source_id),)).fetchone()
            if not source:
                raise InventoryError("ردیف موجودی فعال پیدا نشد.")
            available_book = self._state_balance(conn, source_id, warehouse_id, "قابل برداشت")
            quarantine_book = self._state_balance(conn, source_id, warehouse_id, "قرنطینه")
            book = available_book + quarantine_book
            variance = counted - book
            if variance == 0:
                raise InventoryError("موجودی فیزیکی با مجموع موجودی سیستمی برابر است؛ سند اختلافی نیاز نیست.")
            doc_id, doc_no, now = self._new_document(conn, "انبارگردانی", actor_user_id, reason)
            details = {"reason": reason, "book_quantity": str(book),
                       "counted_quantity": str(counted), "document_no": doc_no}
            postings = []
            if variance > 0:
                # Positive unexplained stocktake differences remain quarantined.
                postings.append(("قرنطینه", variance, "اضافه شمارش قرنطینه"))
            else:
                # First reduce available stock; any remaining shortage reduces quarantine.
                shortage = -variance
                from_available = min(shortage, available_book)
                if from_available > 0:
                    postings.append(("قابل برداشت", -from_available, "کسری انبارگردانی"))
                remaining = shortage - from_available
                if remaining > 0:
                    if remaining > quarantine_book:
                        raise InventoryError("کسری شمارش از مجموع موجودی قابل برداشت و قرنطینه بیشتر است.")
                    postings.append(("قرنطینه", -remaining, "کسری انبارگردانی قرنطینه"))
            for index, (state, delta, event) in enumerate(postings):
                conn.execute("""INSERT INTO inventory_ledger(
                    id,source_id,warehouse_id,warehouse_name,document_id,event_type,
                    quantity_delta,stock_state,occurred_at,actor_user_id,details_json
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                    (_id(), str(source_id), str(warehouse_id), str(warehouse_name), doc_id,
                     event, str(delta), state, now, str(actor_user_id),
                     json.dumps(details, ensure_ascii=False)))
                self._document_line(conn, doc_id, source, warehouse_id, warehouse_name,
                                    book, delta, state,
                                    counted_quantity=counted if index == 0 else None,
                                    details=dict(details, posting_index=index + 1))
            # One valuation event covers the net physical variance, independent
            # of whether the shortage was taken from available stock or quarantine.
            if str(source["source_type"] or "") != "امانی":
                valuation_event = "تعدیل مثبت" if variance > 0 else "تعدیل منفی"
                self._record_owned_valuation_movement(
                    conn, source, warehouse_id, variance, valuation_event,
                    "stocktake:" + str(doc_id), actor_user_id, details, now)
        return {"id": doc_id, "document_no": doc_no, "book_quantity": book,
                "counted_quantity": counted, "variance": variance,
                "stock_state": postings[0][0]}

    def list_documents(self, document_type=None, limit=200):
        """Return warehouse documents plus purchase-linked stock events.

        Purchase invoice/return events are stored through the idempotent outbox
        into the immutable ledger. They have no inventory_documents row, so they
        are projected here as read-only report records without inventing IDs or
        mutating the ledger.
        """
        sql = "SELECT * FROM inventory_documents"
        params = []
        if document_type and document_type not in ("ورود از خرید", "برگشت به فروشنده"):
            if document_type in ("ثبت ورود کالا", "انتقال به قرنطینه", "ثبت ضایعات"):
                sql += " WHERE document_type='تعدیل'"
            else:
                sql += " WHERE document_type=?"
                params.append(str(document_type))
        elif document_type in ("ورود از خرید", "برگشت به فروشنده"):
            sql += " WHERE 1=0"
        sql += " ORDER BY document_date DESC,created_at DESC,document_no DESC LIMIT ?"
        params.append(int(limit))
        result = []
        for doc in self.database.connection.execute(sql, params).fetchall():
            item = dict(doc)
            special_event = self.database.connection.execute(
                "SELECT event_type FROM inventory_ledger WHERE document_id=? "
                "AND event_type IN ('ثبت ورود کالا','ثبت در قرنطینه','ثبت ضایعات') ORDER BY rowid LIMIT 1",
                (doc["id"],),
            ).fetchone()
            if special_event:
                event_to_document = {
                    "ثبت ورود کالا": "ثبت ورود کالا",
                    "ثبت در قرنطینه": "انتقال به قرنطینه",
                    "ثبت ضایعات": "ثبت ضایعات",
                }
                item["document_type"] = event_to_document.get(
                    special_event["event_type"], special_event["event_type"])
                reason_prefixes = ("ورود کالا: ", "انتقال به قرنطینه: ", "ثبت ضایعات: ")
                for prefix in reason_prefixes:
                    if item.get("reason", "").startswith(prefix):
                        item["reason"] = item["reason"][len(prefix):]
                        break
            if document_type and item.get("document_type") != document_type:
                continue
            item["lines"] = [dict(row) for row in self.database.connection.execute(
                """SELECT l.*,s.product_name,s.product_code,s.owner_name,s.consignment_no,
                          s.cargo_mark,s.grade,s.product_id,s.owner_party_id,s.source_type,
                          s.source_document_no,s.supplier_name
                   FROM inventory_document_lines l
                   JOIN inventory_sources s ON s.id=l.source_id
                   WHERE l.document_id=? ORDER BY l.rowid""",
                (doc["id"],)).fetchall()]
            item["lines"].sort(key=_document_line_order)
            result.append(item)
        external_sql = """SELECT l.*,s.product_name,s.product_code,s.owner_name,s.consignment_no,
                             s.cargo_mark,s.grade,s.product_id,s.owner_party_id,s.source_type,
                             s.source_document_no,s.supplier_name,s.base_unit_name,
                             s.source_document_date,s.source_document_created_at
                          FROM inventory_ledger l JOIN inventory_sources s ON s.id=l.source_id
                          WHERE l.document_id IS NULL AND s.source_type='خرید'
                            AND l.event_type IN ('ورود از خرید','برگشت به فروشنده')
                          ORDER BY l.occurred_at DESC LIMIT ?"""
        for row in self.database.connection.execute(external_sql, (int(limit),)).fetchall():
            data = dict(row)
            try:
                details = json.loads(data.get("details_json") or "{}")
            except Exception:
                details = {}
            event_type = data.get("event_type", "گردش خرید")
            is_return = event_type == "برگشت به فروشنده"
            doc_no = details.get("purchase_return_no") if is_return else details.get("purchase_no")
            line = {
                "source_id": data.get("source_id"), "product_name": data.get("product_name"),
                "product_code": data.get("product_code"), "owner_name": data.get("owner_name"),
                "consignment_no": data.get("consignment_no"), "cargo_mark": data.get("cargo_mark"),
                "grade": data.get("grade"), "product_id": data.get("product_id"),
                "owner_party_id": data.get("owner_party_id"), "source_type": data.get("source_type"),
                "source_document_no": data.get("source_document_no"), "supplier_name": data.get("supplier_name"),
                "warehouse_id": data.get("warehouse_id"), "warehouse_name": data.get("warehouse_name"),
                "base_unit_name": data.get("base_unit_name"), "variance_quantity": data.get("quantity_delta"),
                "stock_state": data.get("stock_state"), "counted_quantity": None,
                "details_json": data.get("details_json", "{}"),
            }
            if not document_type or document_type == event_type:
                # Purchase receipt rows use their source invoice date; a supplier
                # return uses the return document's own date/time. Legacy return
                # ledger events safely fall back to the posting timestamp.
                if is_return:
                    report_date = str(details.get("purchase_return_date") or data.get("occurred_at", "")[:10])
                    report_created_at = str(details.get("purchase_return_created_at") or data.get("occurred_at", ""))
                else:
                    report_date = str(data.get("source_document_date") or data.get("occurred_at", "")[:10])
                    report_created_at = str(data.get("source_document_created_at") or data.get("occurred_at", ""))
                result.append({
                    "id": "external:" + str(data.get("id")),
                    "document_no": doc_no or data.get("id", ""),
                    "document_type": event_type, "status": "قطعی",
                    "document_date": report_date,
                    "reason": details.get("reason", ""),
                    "created_at": report_created_at,
                    "created_by_user_id": data.get("actor_user_id", ""),
                    "lines": [line],
                })
        result.sort(key=lambda item: (
            str(item.get("document_date") or ""),
            str(item.get("created_at") or ""),
            str(item.get("document_no") or ""),
        ), reverse=True)
        return result[:int(limit)]

    def get_consignment_stock_summaries(self, consignment_ids):
        """Return read-only stock and sale-event facts for selected consignments.

        The dashboard uses these facts only to display the status pill in its
        recent-consignments table. Balances are aggregated across warehouses.
        """
        ids = tuple(dict.fromkeys(str(value).strip() for value in (consignment_ids or ())
                                  if str(value or "").strip()))
        if not ids:
            return {}
        placeholders = ",".join("?" for _ in ids)
        rows = self.database.connection.execute(
            """SELECT s.consignment_id,
                      decimal_sum(l.quantity_delta) AS remaining_quantity,
                      SUM(CASE WHEN l.event_type='فروش' THEN 1 ELSE 0 END) AS sale_event_count
               FROM inventory_sources s
               JOIN inventory_ledger l ON l.source_id=s.id
               WHERE s.source_type='امانی' AND s.source_status='فعال'
                 AND s.consignment_id IN ({})
               GROUP BY s.consignment_id""".format(placeholders), ids,
        ).fetchall()
        return {
            str(row["consignment_id"]): {
                "remaining_quantity": Decimal(str(row["remaining_quantity"] or "0")),
                "sale_event_count": int(row["sale_event_count"] or 0),
            }
            for row in rows
        }

    def list_balance_parties(self, search="", warehouse_id="", source_type=""):
        """Return distinct parties with positive stock using a bounded SQL projection.

        This is the data source for the inventory party picker. It intentionally
        mirrors list_balances(include_zero=False): a source contributes only when
        at least one warehouse/state group has a positive exact Decimal balance.
        """
        clauses = ["s.source_status='فعال'"]
        params = []
        if source_type:
            clauses.append("s.source_type=?")
            params.append(str(source_type))
        ledger_filters = []
        ledger_params = []
        if warehouse_id:
            ledger_filters.append("l.warehouse_id=?")
            ledger_params.append(str(warehouse_id))
        ledger_where = " AND ".join(["l.source_id=s.id"] + ledger_filters)
        search_text = str(search or "").strip()
        search_having = ""
        if search_text:
            search_having = " AND rasme_search_matches(?,s.product_name,s.owner_name,"
            search_having += "s.consignment_no,s.source_document_no,s.supplier_name,"
            search_having += "s.cargo_mark,s.grade,MIN(l.warehouse_name),s.product_code)=1"
        sql = """SELECT DISTINCT
                    CASE WHEN s.source_type='خرید' THEN s.supplier_party_id ELSE s.owner_party_id END AS party_id,
                    CASE WHEN s.source_type='خرید' THEN s.supplier_name ELSE s.owner_name END AS party_name,
                    s.source_type
                FROM inventory_sources s
                WHERE {source_where}
                  AND EXISTS (
                    SELECT 1 FROM inventory_ledger l
                    WHERE {ledger_where}
                    GROUP BY l.warehouse_id,l.stock_state
                    HAVING rasme_decimal_positive(decimal_sum(l.quantity_delta))=1{search_having}
                  )
                ORDER BY party_name COLLATE NOCASE,party_id""".format(
                    source_where=" AND ".join(clauses),
                    ledger_where=ledger_where,
                    search_having=search_having,
                )
        params.extend(ledger_params)
        if search_text:
            params.append(search_text)
        rows = self.database.connection.execute(sql, params).fetchall()
        records = {}
        for row in rows:
            party_id = str(row["party_id"] or "").strip()
            party_name = str(row["party_name"] or "").strip()
            if not party_id or not party_name:
                continue
            record = records.setdefault(party_id, {
                "id": party_id, "display_name": party_name, "mobile": "", "role_titles": [],
            })
            role_title = "تأمین‌کننده" if str(row["source_type"] or "") == "خرید" else "صاحب بار"
            if role_title not in record["role_titles"]:
                record["role_titles"].append(role_title)
        return sorted(records.values(), key=lambda item: (item["display_name"].casefold(), item["id"]))

    def _stage571_is_legacy_waste_writeoff(self, item):
        """Recognize an unpaired legacy write-off only from explicit waste evidence."""
        event_text = self._stage564_event_text(item.get("event_type"))
        compact_event = event_text.replace(" ", "")
        try:
            quantity = Decimal(str(item.get("quantity_delta") or "0"))
        except Exception:
            return False
        if quantity >= 0:
            return False
        known_writeoff_events = {"ثبتضایعات", "ثبتضایعاتکالا", "ثبتضایعاتانبار"}
        if compact_event in known_writeoff_events:
            return True
        # A negative sale-return event is not a write-off by itself; it may be a
        # reversal. Require an explicit waste movement marker for return records.
        is_return_event = compact_event in {"برگشتازفروش", "برگشتفروش"}
        details = self._stage564_details_object(item)
        movement = self._stage564_event_text(details.get("movement_type")).replace(" ", "").casefold()
        explicit_movement = movement in {
            "waste", "writeoff", "write_off", "waste_writeoff", "legacy_waste_writeoff",
            "ثبتضایعات", "ثبتضایعاتکالا", "ثبتضایعاتانبار",
            "legacy_waste_stock_migration", "move_legacy_waste_balances_to_warehouse",
        }
        event_has_waste = ("ضایعات" in event_text) or ("waste" in event_text.casefold())
        reason_text = " ".join(
            [str(item.get("document_reason") or ""), str(item.get("document_type") or "")]
            + [str(details.get(key) or "") for key in (
                "reason", "description", "note", "action", "operation", "document_reason",
            )]
        )
        reason_text = self._stage564_event_text(reason_text).casefold()
        reason_has_waste = ("ضایعات" in reason_text) or ("waste" in reason_text)
        details_have_waste_state = self._stage564_details_indicate_waste(details)
        if is_return_event:
            return explicit_movement or (event_has_waste and explicit_movement)
        return explicit_movement or event_has_waste or reason_has_waste or details_have_waste_state

    def _stage571_virtual_legacy_waste_rows(self, search="", warehouse_id="", owner_party_id="",
                                            supplier_party_id="", party_id="", source_type=""):
        """Project unpaired historic waste write-offs as read-only, non-sellable rows.

        Some old records contain only the negative source-side posting. These rows
        become visible in the Waste tab as virtual projections; no inventory ledger
        rows or database balances are changed by listing them. The projection is
        limited to rows with explicit waste evidence and skips records already paired
        with a waste posting or reversed by a later immutable ledger event.
        """
        connection = self.database.connection
        try:
            ledger_rows = [dict(row) for row in connection.execute(
                """SELECT l.id,l.source_id,l.warehouse_id,l.warehouse_name,l.document_id,l.event_type,
                          l.quantity_delta,l.stock_state,l.occurred_at,l.actor_user_id,l.details_json,
                          d.reason AS document_reason,d.document_type AS document_type
                   FROM inventory_ledger l
                   LEFT JOIN inventory_documents d ON d.id=l.document_id
                   ORDER BY l.occurred_at,l.id"""
            ).fetchall()]
        except Exception:
            return []

        represented_pairs = set()
        reversed_quantity_by_id = {}
        for item in ledger_rows:
            details = self._stage564_details_object(item)
            reversed_id = str(details.get("reverses_ledger_id") or "").strip()
            if reversed_id:
                try:
                    reversal_qty = Decimal(str(item.get("quantity_delta") or "0"))
                except Exception:
                    reversal_qty = Decimal("0")
                if reversal_qty > 0:
                    reversed_quantity_by_id[reversed_id] = (
                        reversed_quantity_by_id.get(reversed_id, Decimal("0")) + reversal_qty
                    )
            source_id = str(item.get("source_id") or "")
            document_id = str(item.get("document_id") or "")
            try:
                quantity = Decimal(str(item.get("quantity_delta") or "0"))
            except Exception:
                continue
            if source_id and document_id and quantity > 0 and self._stage564_is_waste_balance_row(item):
                represented_pairs.add((source_id, document_id))

        try:
            markers = {str(row[0]) for row in connection.execute(
                "SELECT external_event_id FROM inventory_external_events "
                "WHERE external_event_id LIKE 'stage563-waste:writeoff:%' "
                "OR external_event_id LIKE 'stage564-waste:writeoff:%'"
            ).fetchall()}
        except Exception:
            markers = set()
        marked_out_ids = {
            marker.split("writeoff:", 1)[-1] for marker in markers if "writeoff:" in marker
        }
        try:
            source_map = {
                str(row["id"]): dict(row)
                for row in connection.execute("SELECT * FROM inventory_sources").fetchall()
            }
        except Exception:
            return []

        wanted_warehouse = str(warehouse_id or "")
        wanted_owner = str(owner_party_id or "")
        wanted_supplier = str(supplier_party_id or "")
        wanted_party = str(party_id or "")
        wanted_type = str(source_type or "")
        search_text = str(search or "").strip()
        candidates = {}
        for item in ledger_rows:
            if not self._stage571_is_legacy_waste_writeoff(item):
                continue
            try:
                quantity = Decimal(str(item.get("quantity_delta") or "0"))
            except Exception:
                continue
            item_id = str(item.get("id") or "")
            source_id = str(item.get("source_id") or "")
            document_id = str(item.get("document_id") or "")
            if not source_id or item_id in marked_out_ids:
                continue
            if document_id and (source_id, document_id) in represented_pairs:
                continue
            if wanted_warehouse and str(item.get("warehouse_id") or "") != wanted_warehouse:
                continue
            source = source_map.get(source_id)
            if source is None:
                continue
            if wanted_owner and str(source.get("owner_party_id") or "") != wanted_owner:
                continue
            if wanted_supplier and str(source.get("supplier_party_id") or "") != wanted_supplier:
                continue
            if wanted_party and wanted_party not in (
                    str(source.get("owner_party_id") or ""),
                    str(source.get("supplier_party_id") or "")):
                continue
            if wanted_type and str(source.get("source_type") or "") != wanted_type:
                continue
            warehouse_name = str(item.get("warehouse_name") or source.get("warehouse_name") or "")
            if search_text and not search_matches(
                    search_text, source.get("product_name"), source.get("owner_name"),
                    source.get("consignment_no"), source.get("source_document_no"),
                    source.get("supplier_name"), source.get("cargo_mark"), source.get("grade"),
                    warehouse_name, source.get("product_code")):
                continue

            reversed_qty = min(-quantity, reversed_quantity_by_id.get(item_id, Decimal("0")))
            remaining = -quantity - reversed_qty
            if remaining <= 0:
                continue
            key = (source_id, str(item.get("warehouse_id") or ""))
            record = candidates.setdefault(key, {
                "source": source,
                "warehouse_id": str(item.get("warehouse_id") or ""),
                "warehouse_name": warehouse_name,
                "balance": Decimal("0"),
                "latest_occurred_at": str(item.get("occurred_at") or ""),
            })
            record["balance"] += remaining
            record["latest_occurred_at"] = max(
                record["latest_occurred_at"], str(item.get("occurred_at") or ""))

        rows = []
        for item in candidates.values():
            balance = item["balance"]
            if balance <= 0:
                continue
            row = dict(item["source"])
            row["original_warehouse_id"] = item["warehouse_id"]
            row["original_warehouse_name"] = item["warehouse_name"]
            row["balance_warehouse_id"] = item["warehouse_id"]
            row["balance_warehouse_name"] = item["warehouse_name"]
            row["warehouse_id"] = item["warehouse_id"]
            row["warehouse_name"] = item["warehouse_name"]
            row["stock_state"] = "ضایعات"
            row["balance"] = balance
            row["created_by_user_id"] = ""
            row["_stage571_virtual_legacy_waste"] = True
            row["_stage571_legacy_note"] = "نمایش محاسباتی سابقه قدیمی؛ دفتر اصلی تغییر نکرده است"
            rows.append(row)
        return rows
    def list_balances(self, search="", warehouse_id="", owner_party_id="", supplier_party_id="",
                      party_id="", source_type="", include_zero=False, limit=None, offset=0,
                      stock_state="", _balance_pairs=None):
        """Return canonical inventory balances, including non-sellable waste.

        The classification is based on normalized stock-state and immutable
        return-disposition metadata. SQLite JSON extraction is guarded with
        json_valid so malformed legacy details cannot make the inventory screen
        fail. Waste balances are always non-sellable and never folded into the
        available or quarantine buckets.
        """
        # STAGE564_WASTE_HISTORY_NET_RECONCILIATION
        # STAGE571_READ_ONLY_LEGACY_WASTE_PROJECTION
        def norm_sql(expression):
            value = expression
            for codepoint in (8203, 8204, 8205, 8206, 8207, 8234, 8235, 8236,
                              8237, 8238, 8288, 65279):
                value = "REPLACE({},char({}),'')".format(value, codepoint)
            value = "REPLACE(REPLACE({},'ي','ی'),'ك','ک')".format(value)
            return "TRIM({})".format(value)

        safe_json = "CASE WHEN json_valid(COALESCE(l.details_json,'')) THEN COALESCE(l.details_json,'{}') ELSE '{}' END"
        normalized_state_sql = norm_sql("COALESCE(l.stock_state,'')")
        normalized_event_sql = norm_sql("COALESCE(l.event_type,'')")
        normalized_condition_sql = norm_sql("json_extract({},'$.condition')".format(safe_json))
        normalized_disposition_sql = norm_sql("json_extract({},'$.disposition')".format(safe_json))
        normalized_return_state_sql = norm_sql("json_extract({},'$.stock_state')".format(safe_json))
        normalized_movement_sql = norm_sql("json_extract({},'$.movement_type')".format(safe_json))
        normalized_written_off_from_sql = norm_sql("json_extract({},'$.written_off_from')".format(safe_json))
        nested_allocations_sql = "(COALESCE(json_extract({},'$.allocations_json'),'') LIKE '%\"condition\":\"ضایعات\"%' OR COALESCE(json_extract({},'$.allocations_json'),'') LIKE '%\"stock_state\":\"ضایعات\"%' OR COALESCE(json_extract({},'$.allocations'),'') LIKE '%\"condition\": \"ضایعات\"%')".format(safe_json, safe_json, safe_json)
        details_waste_sql = "(({} IN ('برگشت از فروش','برگشت فروش','برگشتازفروش') AND ({} IN ('ضایعات','ضایعات برگشت فروش','ضایعات برگشت از فروش','ضایعاتبرگشتفروش','ضایعاتبرگشتازفروش','waste','WASTE') OR {} IN ('ضایعات','ضایعات برگشت فروش','ضایعات برگشت از فروش','ضایعاتبرگشتفروش','ضایعاتبرگشتازفروش','waste','WASTE') OR {} IN ('ضایعات','ضایعات برگشت فروش','ضایعات برگشت از فروش','ضایعاتبرگشتفروش','ضایعاتبرگشتازفروش','waste','WASTE') OR {})) OR {} IN ('legacy_return_waste_transfer','legacy_waste_balance_transfer','move_legacy_waste_balances_to_warehouse','legacy_waste_stock_migration') OR {} IN ('انتقال ضایعات به انبار مستقل','ورود ضایعات به انبار مستقل','انتقال سوابق ضایعات قدیمی','ورود ضایعات قدیمی','انتقال ماندهٔ ضایعات به انبار مستقل','ورود ماندهٔ ضایعات به انبار مستقل','بازیابی سوابق ضایعات قدیمی'))".format(
            normalized_event_sql, normalized_condition_sql, normalized_disposition_sql,
            normalized_return_state_sql, nested_allocations_sql, normalized_movement_sql, normalized_event_sql,
        )
        manual_writeoff_sql = "({} IN ('ثبت ضایعات','ثبت ضایعات کالا','ثبت ضایعات انبار') AND CAST(COALESCE(l.quantity_delta,'0') AS REAL)<0)".format(normalized_event_sql)
        raw_quarantine_sql = "({}) IN ('قرنطینه','قرنطینه برگشت فروش','قرنطینه برگشت از فروش','قرنطینهبرگشتفروش','قرنطینهبرگشتازفروش')".format(normalized_state_sql)
        written_off_from_quarantine_sql = "({}) IN ('قرنطینه','قرنطینه برگشت فروش','قرنطینهبرگشتفروش')".format(normalized_written_off_from_sql)
        state_sql = "CASE WHEN {} THEN CASE WHEN {} OR {} THEN 'قرنطینه' ELSE 'قابل برداشت' END WHEN ({}) IN ('ضایعات','ضایعات برگشت فروش','ضایعات برگشت از فروش','ضایعاتبرگشتفروش','ضایعاتبرگشتازفروش','waste','WASTE') OR {} THEN 'ضایعات' WHEN {} THEN 'قرنطینه' WHEN ({})='' THEN 'قابل برداشت' ELSE ({}) END".format(
            manual_writeoff_sql, written_off_from_quarantine_sql, raw_quarantine_sql,
            normalized_state_sql, details_waste_sql, raw_quarantine_sql,
            normalized_state_sql, normalized_state_sql,
        )
        waste_sql = "({}='ضایعات')".format(state_sql)
        sql = """SELECT s.*,
                        (SELECT il.actor_user_id FROM inventory_ledger il
                         WHERE il.source_id=s.id ORDER BY il.occurred_at ASC,il.id ASC LIMIT 1) AS created_by_user_id,
                        l.warehouse_id AS balance_warehouse_id,
                        MIN(l.warehouse_name) AS balance_warehouse_name,
                        {state_expr} AS stock_state, decimal_sum(l.quantity_delta) AS balance
                 FROM inventory_sources s JOIN inventory_ledger l ON l.source_id=s.id
                 WHERE (s.source_status='فعال' OR {waste_expr})""".format(
                     state_expr=state_sql, waste_expr=waste_sql,
                 )
        params = []
        if warehouse_id:
            sql += " AND l.warehouse_id=?"; params.append(str(warehouse_id))
        if owner_party_id:
            sql += " AND s.owner_party_id=?"; params.append(str(owner_party_id))
        if supplier_party_id:
            sql += " AND s.supplier_party_id=?"; params.append(str(supplier_party_id))
        if party_id:
            sql += " AND (s.owner_party_id=? OR s.supplier_party_id=?)"
            params.extend((str(party_id), str(party_id)))
        if source_type:
            sql += " AND s.source_type=?"; params.append(str(source_type))
        # Private, read-only restriction used when a display row needs the
        # sellable balance for only the source/warehouse pairs on the current
        # page.  It prevents a second full inventory scan during every refresh.
        if _balance_pairs:
            pair_clauses = []
            for source_id, pair_warehouse_id in _balance_pairs:
                pair_clauses.append("(s.id=? AND l.warehouse_id=?)")
                params.extend((str(source_id), str(pair_warehouse_id)))
            sql += " AND (" + " OR ".join(pair_clauses) + ")"
        requested_state = self._stage563_waste_state(stock_state) if str(stock_state or "").strip() else ""
        if requested_state:
            if requested_state == "ضایعات":
                sql += " AND {}".format(waste_sql)
            else:
                sql += " AND {}=?".format(state_sql); params.append(requested_state)
        sql += " GROUP BY s.id,l.warehouse_id,{}".format(state_sql)
        having = []
        if not include_zero:
            having.append("rasme_decimal_positive(decimal_sum(l.quantity_delta))=1")
        if str(search or "").strip():
            having.append("""rasme_search_matches(
                ?,s.product_name,s.owner_name,s.consignment_no,s.source_document_no,
                s.supplier_name,s.cargo_mark,s.grade,MIN(l.warehouse_name),s.product_code
            )=1""")
            params.append(str(search))
        if having:
            sql += " HAVING " + " AND ".join(having)
        sql += " ORDER BY s.source_document_date DESC,s.source_document_created_at DESC,"
        sql += "s.created_at DESC,s.source_document_no DESC,s.consignment_no DESC,"
        sql += "s.product_name,s.owner_name,balance_warehouse_name,{}".format(state_sql)
        # For the all-status and waste views, fetch before paging so virtual legacy
        # waste entries participate in the same filter, sort and page as ledger rows.
        projection_view = requested_state in ("", "ضایعات")
        if limit is not None and not projection_view:
            safe_limit = max(1, min(5000, int(limit)))
            safe_offset = max(0, int(offset or 0))
            sql += " LIMIT ? OFFSET ?"
            params.extend((safe_limit, safe_offset))
        raw_rows = self.database.connection.execute(sql, params).fetchall()
        result = []
        for source_row in raw_rows:
            row = dict(source_row)
            row["original_warehouse_id"] = row["warehouse_id"]
            row["original_warehouse_name"] = row["warehouse_name"]
            row["warehouse_id"] = row["balance_warehouse_id"]
            row["warehouse_name"] = row["balance_warehouse_name"]
            row["balance"] = Decimal(str(row.get("balance") or "0"))
            if not include_zero and row["balance"] <= 0:
                continue
            result.append(row)

        if projection_view:
            virtual_rows = self._stage571_virtual_legacy_waste_rows(
                search=search, warehouse_id=warehouse_id, owner_party_id=owner_party_id,
                supplier_party_id=supplier_party_id, party_id=party_id, source_type=source_type,
            )
            by_key = {}
            for row in result:
                key = (str(row.get("id") or ""), str(row.get("warehouse_id") or ""),
                       str(row.get("stock_state") or ""))
                by_key[key] = row
            for virtual in virtual_rows:
                key = (str(virtual.get("id") or ""), str(virtual.get("warehouse_id") or ""), "ضایعات")
                if key in by_key:
                    by_key[key]["balance"] = Decimal(str(by_key[key].get("balance") or "0")) + Decimal(str(virtual["balance"]))
                    by_key[key]["_stage571_virtual_legacy_waste"] = True
                    by_key[key]["_stage571_legacy_note"] = virtual.get("_stage571_legacy_note", "")
                else:
                    result.append(virtual)
                    by_key[key] = virtual
            result.sort(key=lambda row: (
                str(row.get("source_document_date") or "0000-00-00"),
                str(row.get("source_document_created_at") or row.get("created_at") or ""),
                str(row.get("source_document_no") or row.get("consignment_no") or ""),
                str(row.get("product_name") or ""),
                str(row.get("warehouse_name") or ""),
                str(row.get("stock_state") or ""),
            ), reverse=True)
            if limit is not None:
                safe_limit = max(1, min(5000, int(limit)))
                safe_offset = max(0, int(offset or 0))
                result = result[safe_offset:safe_offset + safe_limit]

        # `balance` remains the immutable ledger balance for the row's own
        # state, because operational actions (quarantine release, waste review,
        # etc.) must use that amount.  The UI also needs a distinct, sellable
        # number: quarantine and waste must never inflate available stock.
        for row in result:
            row["state_balance"] = Decimal(str(row.get("balance") or "0"))
            if requested_state == "قابل برداشت":
                row["available_balance"] = row["state_balance"]
        if result and requested_state != "قابل برداشت":
            pairs = sorted({
                (str(row.get("id") or ""), str(row.get("warehouse_id") or ""))
                for row in result
                if row.get("id") and row.get("warehouse_id")
            })
            if pairs:
                available_by_pair = {}
                # Stay comfortably below SQLite's parameter/expression limits on
                # large installations. A typical page needs one batch, while a
                # legacy all-status view can include many source/warehouse pairs.
                for start in range(0, len(pairs), 350):
                    batch_pairs = pairs[start:start + 350]
                    available_rows = self.list_balances(
                        search=search, warehouse_id=warehouse_id,
                        owner_party_id=owner_party_id, supplier_party_id=supplier_party_id,
                        party_id=party_id, source_type=source_type,
                        include_zero=True, limit=None, offset=0,
                        stock_state="قابل برداشت", _balance_pairs=batch_pairs,
                    )
                    for item in available_rows:
                        pair = (str(item.get("id") or ""), str(item.get("warehouse_id") or ""))
                        available_by_pair[pair] = Decimal(str(item.get("balance") or "0"))
                for row in result:
                    pair = (str(row.get("id") or ""), str(row.get("warehouse_id") or ""))
                    row["available_balance"] = available_by_pair.get(pair, Decimal("0"))
        return result


    def source_history(self, source_id):
        # Report-facing movement history is newest-first, like every other
        # transaction/report table.  Ledger calculations continue to query
        # their own chronological streams explicitly where required.
        rows=self.database.connection.execute("SELECT * FROM inventory_ledger WHERE source_id=? ORDER BY occurred_at DESC,id DESC",(str(source_id),)).fetchall()
        return [dict(r) for r in rows]

    def get_source_balance(self, source_id, warehouse_id, stock_state="قابل برداشت"):
        row = self.database.connection.execute("""SELECT source_type,source_document_no,supplier_name
            FROM inventory_sources WHERE id=? AND source_status='فعال'""", (str(source_id),)).fetchone()
        if not row:
            return Decimal("0")
        rows = self.database.connection.execute("""SELECT quantity_delta FROM inventory_ledger
            WHERE source_id=? AND warehouse_id=? AND stock_state=?""",
            (str(source_id), str(warehouse_id), str(stock_state))).fetchall()
        return sum((Decimal(str(item[0])) for item in rows), Decimal("0"))

    def get_source_balances(self, source_id, stock_state="قابل برداشت"):
        """Return positive balances for one source in every warehouse."""
        source = self.database.connection.execute(
            "SELECT id FROM inventory_sources WHERE id=? AND source_status='فعال'", (str(source_id),)).fetchone()
        if not source:
            return []
        rows = self.database.connection.execute("""SELECT warehouse_id,warehouse_name,quantity_delta
            FROM inventory_ledger WHERE source_id=? AND stock_state=? ORDER BY occurred_at,id""",
            (str(source_id), str(stock_state))).fetchall()
        balances = {}
        for row in rows:
            key = (str(row["warehouse_id"]), str(row["warehouse_name"]))
            balances[key] = balances.get(key, Decimal("0")) + Decimal(str(row["quantity_delta"]))
        return [{"warehouse_id": key[0], "warehouse_name": key[1], "balance": value}
                for key, value in balances.items() if value > 0]

    def _new_document(self, conn, doc_type, actor, reason=""):
        now=_now(); doc_id=_id()
        if self.numbering_service is not None:
            number=self.numbering_service.next_number("document")
        else:
            number="SAN-{}".format(doc_id[:8].upper())
        conn.execute("INSERT INTO inventory_documents(id,document_no,document_type,status,document_date,reason,created_at,created_by_user_id) VALUES(?,?,?,'قطعی',?,?,?,?)",
                     (doc_id,number,doc_type,now[:10],normalize_persian_display(reason or ""),now,str(actor or "")))
        return doc_id,number,now

    def transfer(self, source_id, from_warehouse_id, from_warehouse_name, to_warehouse_id, to_warehouse_name, quantity, actor_user_id, reason=""):
        qty=_qty(quantity)
        if str(from_warehouse_id)==str(to_warehouse_id): raise InventoryError("انبار مبدأ و مقصد نباید یکسان باشند.")
        now=_now()
        with self.database.transaction() as conn:
            source=conn.execute("SELECT * FROM inventory_sources WHERE id=? AND source_status='فعال'",(str(source_id),)).fetchone()
            if not source: raise InventoryError("ردیف موجودی فعال پیدا نشد.")
            available=self._balance(conn,source_id,from_warehouse_id)
            if qty>available: raise InventoryError("موجودی این ردیف کالا کافی نیست؛ خروج بیشتر از مانده مجاز نیست.")
            doc_id,doc_no,now=self._new_document(conn,"انتقال",actor_user_id,reason)
            details=json.dumps({"document_no":doc_no,"reason":normalize_persian_display(reason or "")},ensure_ascii=False)
            conn.execute("INSERT INTO inventory_ledger(id,source_id,warehouse_id,warehouse_name,document_id,event_type,quantity_delta,stock_state,occurred_at,actor_user_id,details_json) VALUES(?,?,?,?,?,?,?,?,?,?,?)",(_id(),str(source_id),str(from_warehouse_id),str(from_warehouse_name),doc_id,"انتقال خروج",str(-qty),"قابل برداشت",now,str(actor_user_id),details))
            conn.execute("INSERT INTO inventory_ledger(id,source_id,warehouse_id,warehouse_name,document_id,event_type,quantity_delta,stock_state,occurred_at,actor_user_id,details_json) VALUES(?,?,?,?,?,?,?,?,?,?,?)",(_id(),str(source_id),str(to_warehouse_id),str(to_warehouse_name),doc_id,"انتقال ورود",str(qty),"قابل برداشت",now,str(actor_user_id),details))
            if str(source["source_type"] or "") != "امانی":
                product_id = str(source["product_id"] or "")
                method_row = conn.execute("SELECT setting_value FROM inventory_valuation_settings WHERE setting_key='method'").fetchone()
                method = str(method_row[0]) if method_row else "میانگین موزون متحرک"
                # FIFO consumes the source/layer chronology. Moving average is
                # product-and-warehouse based, so transfers must use the source
                # warehouse's whole product pool, not the selected purchase source.
                if method == "FIFO":
                    pool = conn.execute("SELECT decimal_sum(quantity_delta) quantity,COALESCE(SUM(value_delta_minor),0) value_minor FROM inventory_valuation_ledger WHERE product_id=? AND warehouse_id=? AND source_id=? AND event_type<>'تغییر روش ارزش‌گذاری'", (product_id, str(from_warehouse_id), str(source_id))).fetchone()
                else:
                    pool = conn.execute("SELECT decimal_sum(quantity_delta) quantity,COALESCE(SUM(value_delta_minor),0) value_minor FROM inventory_valuation_ledger WHERE product_id=? AND warehouse_id=? AND event_type<>'تغییر روش ارزش‌گذاری'", (product_id, str(from_warehouse_id))).fetchone()
                pool_qty = Decimal(str(pool["quantity"] or "0"))
                pool_value = int(pool["value_minor"] or 0)
                if pool_qty <= 0 or (method == "FIFO" and qty > pool_qty):
                    raise InventoryError("موجودی قابل ارزش‌گذاری برای انتقال کافی نیست؛ انتقال لغو شد.")
                allocations = []
                if method == "FIFO":
                    from .inventory_valuation import calculate_fifo_cost
                    layer_rows = conn.execute("""SELECT v.source_id, decimal_sum(v.quantity_delta) quantity,
                        SUM(v.value_delta_minor) value_minor,
                        COALESCE(NULLIF(s.source_document_date,''), MIN(v.occurred_at)) first_at,
                        COALESCE(NULLIF(s.source_document_created_at,''), MIN(v.occurred_at)) tie_at
                        FROM inventory_valuation_ledger v LEFT JOIN inventory_sources s ON s.id=v.source_id
                        WHERE v.product_id=? AND v.warehouse_id=? AND v.source_id=? AND v.event_type<>'تغییر روش ارزش‌گذاری'
                        GROUP BY v.source_id HAVING decimal_sum(v.quantity_delta)>0
                        ORDER BY first_at,tie_at,v.source_id""", (product_id, str(from_warehouse_id), str(source_id))).fetchall()
                    layers = [{"source_id": str(row["source_id"] or ""),
                               "quantity": Decimal(str(row["quantity"] or "0")),
                               "unit_cost_minor": Decimal(int(row["value_minor"] or 0)) / Decimal(str(row["quantity"] or "1"))}
                              for row in layer_rows]
                    calculated = calculate_fifo_cost(str(qty), layers)
                    allocations = list(calculated["allocations"])
                else:
                    unit_cost = Decimal(pool_value) / pool_qty
                    moved_value = int((qty * unit_cost).quantize(Decimal("1"), rounding=__import__("decimal").ROUND_HALF_UP))
                    allocations = [{"source_id": str(source_id), "quantity": qty,
                                    "unit_cost_minor": unit_cost, "cost_minor": moved_value}]
                remaining_value = int(sum(int(item.get("cost_minor", 0)) for item in allocations))
                for index, allocation in enumerate(allocations):
                    layer_source_id = str(allocation.get("source_id") or source_id)
                    layer_qty = Decimal(str(allocation["quantity"]))
                    layer_unit_cost = Decimal(str(allocation["unit_cost_minor"]))
                    layer_value = int(allocation.get("cost_minor", int((layer_qty * layer_unit_cost).quantize(Decimal("1"), rounding=__import__("decimal").ROUND_HALF_UP))))
                    if index == len(allocations) - 1:
                        layer_value = remaining_value
                    remaining_value -= layer_value
                    for suffix, wh_id, event_name, q_delta, v_delta in (
                        ("out", str(from_warehouse_id), "انتقال خروج", -layer_qty, -layer_value),
                        ("in", str(to_warehouse_id), "انتقال ورودی", layer_qty, layer_value),
                    ):
                        event_key = "transfer-{}:{}:layer:{}".format(suffix, doc_id, index)
                        valuation_details = {"document_no": doc_no, "reason": str(reason or ""),
                                             "transfer_layer_source_id": layer_source_id,
                                             "transfer_allocation_index": index}
                        conn.execute("INSERT INTO inventory_valuation_ledger(id,event_key,product_id,warehouse_id,source_id,event_type,quantity_delta,value_delta_minor,unit_cost_minor,occurred_at,actor_user_id,details_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                            (_id(), event_key, product_id, wh_id, layer_source_id, event_name,
                             str(q_delta), int(v_delta), str(layer_unit_cost), now,
                             str(actor_user_id), json.dumps(valuation_details, ensure_ascii=False)))
            self._document_line(conn, doc_id, source, from_warehouse_id, from_warehouse_name, available, -qty, "قابل برداشت", details={"operation": "transfer_out", "to_warehouse_id": str(to_warehouse_id)})
            self._document_line(conn, doc_id, source, to_warehouse_id, to_warehouse_name, Decimal("0"), qty, "قابل برداشت", details={"operation": "transfer_in", "from_warehouse_id": str(from_warehouse_id)})
        return {"id":doc_id,"document_no":doc_no,"quantity":qty}

    def issue(self, source_id, warehouse_id, warehouse_name, quantity, actor_user_id, reason):
        qty=_qty(quantity)
        reason=normalize_persian_display(reason or "").strip()
        if len(reason)<3: raise InventoryError("علت حواله خروج را وارد کنید.")
        with self.database.transaction() as conn:
            source=conn.execute("SELECT id FROM inventory_sources WHERE id=? AND source_status='فعال'",(str(source_id),)).fetchone()
            if not source: raise InventoryError("ردیف موجودی فعال پیدا نشد.")
            if qty>self._balance(conn,source_id,warehouse_id): raise InventoryError("موجودی این ردیف کالا کافی نیست؛ موجودی منفی مجاز نیست.")
            doc_id,doc_no,now=self._new_document(conn,"حواله خروج",actor_user_id,reason)
            conn.execute("INSERT INTO inventory_ledger(id,source_id,warehouse_id,warehouse_name,document_id,event_type,quantity_delta,stock_state,occurred_at,actor_user_id,details_json) VALUES(?,?,?,?,?,?,?,?,?,?,?)",(_id(),str(source_id),str(warehouse_id),str(warehouse_name),doc_id,"حواله خروج",str(-qty),"قابل برداشت",now,str(actor_user_id),json.dumps({"reason":reason},ensure_ascii=False)))
            source = conn.execute("SELECT * FROM inventory_sources WHERE id=?", (str(source_id),)).fetchone()
            self._document_line(conn, doc_id, source, warehouse_id, warehouse_name, self._balance(conn, source_id, warehouse_id) + qty, -qty, "قابل برداشت", details={"reason": reason})
            self._record_owned_valuation_movement(conn, source, warehouse_id, -qty, "حواله خروج",
                "issue:{}".format(doc_id), actor_user_id, {"document_no": doc_no, "reason": reason})
        return {"id":doc_id,"document_no":doc_no,"quantity":qty}

    def issue_sale_quantity(self, source_id, warehouse_id, warehouse_name, quantity,
                            sales_no, sales_line_id, customer_party_id, customer_name,
                            actor_user_id, idempotency_key=None):
        """Deduct sellable quantity from one traceable source for a confirmed sale.

        The external event key makes cross-database retries safe. The source
        snapshot remains unchanged; only an immutable ledger movement is added.
        """
        qty = _qty(quantity, "مقدار فروش")
        key = str(idempotency_key or "").strip()
        if not key:
            raise InventoryError("شناسه یکتای رویداد فروش الزامی است.")
        with self.database.transaction() as conn:
            prior = conn.execute(
                "SELECT ledger_id FROM inventory_external_events WHERE external_event_id=?",
                (key,),
            ).fetchone()
            if prior:
                return {"source_id": str(source_id), "quantity": qty, "duplicate": True,
                        "ledger_id": str(prior["ledger_id"])}
            source = conn.execute("""SELECT * FROM inventory_sources
                WHERE id=? AND source_status='فعال'""", (str(source_id),)).fetchone()
            if not source:
                raise InventoryError("منبع موجودی انتخاب‌شده دیگر فعال نیست.")
            if str(source["warehouse_id"]) != str(warehouse_id):
                # Transferred stock may now live in a different warehouse; the
                # ledger balance, not the source's original warehouse snapshot,
                # determines whether the selected location holds the source.
                balance = self._state_balance(conn, source_id, warehouse_id, "قابل برداشت")
            else:
                balance = self._state_balance(conn, source_id, warehouse_id, "قابل برداشت")
            if qty > balance:
                raise InventoryError("موجودی قابل برداشت این منبع برای فروش کافی نیست؛ فروش بیش از مانده مجاز نیست.")
            now = _now()
            reason = "فروش {}".format(str(sales_no))
            doc_id, doc_no, now = self._new_document(conn, "حواله خروج", actor_user_id, reason)
            details = json.dumps({
                "movement_type": "sale_out", "sales_no": str(sales_no),
                "sales_line_id": str(sales_line_id), "customer_party_id": str(customer_party_id),
                "customer_name": str(customer_name), "source_type": str(source["source_type"]),
                "owner_party_id": str(source["owner_party_id"]), "owner_name": str(source["owner_name"]),
                "cargo_mark": str(source["cargo_mark"]), "reason": reason,
            }, ensure_ascii=False)
            ledger_id = _id()
            conn.execute("""INSERT INTO inventory_ledger(
                id,source_id,warehouse_id,warehouse_name,document_id,event_type,quantity_delta,
                stock_state,occurred_at,actor_user_id,details_json
            ) VALUES(?,?,?,?,?,'فروش',?,'قابل برداشت',?,?,?)""",
                (ledger_id, str(source_id), str(warehouse_id), str(warehouse_name), doc_id,
                 str(-qty), now, str(actor_user_id), details))
            self._document_line(conn, doc_id, source, warehouse_id, warehouse_name,
                                balance, -qty, "قابل برداشت", details={
                                    "movement_type": "sale_out", "sales_no": str(sales_no),
                                    "sales_line_id": str(sales_line_id), "external_event_id": key,
                                })
            conn.execute("""INSERT INTO inventory_external_events(
                external_event_id,source_id,ledger_id,event_type,created_at
            ) VALUES(?,?,?,?,?)""", (key, str(source_id), ledger_id, "فروش", now))
            # Cost valuation is deliberately isolated from physical stock posting.
            # A missing/invalid cost layer must not roll back the immutable physical
            # sale movement or leave sales_outbox in "inventory not posted" state.
            method_row = conn.execute("SELECT setting_value FROM inventory_valuation_settings WHERE setting_key='method'").fetchone()
            method = str(method_row[0]) if method_row else "میانگین موزون متحرک"
            valuation_key = "sale:" + key
            valuation_details = {"sales_no": str(sales_no), "sales_line_id": str(sales_line_id),
                                 "method": method, "physical_external_event_id": key,
                                 "warehouse_id": str(warehouse_id)}
            valuation_pending = False
            if str(source["source_type"] or "") != "امانی":
                previous_pending = conn.execute("""SELECT 1 FROM inventory_valuation_outbox
                    WHERE product_id=? AND warehouse_id=? AND status='در انتظار ثبت' LIMIT 1""",
                    (str(source["product_id"] or ""), str(warehouse_id))).fetchone()
                if previous_pending:
                    self._enqueue_valuation_event(
                        conn, source, warehouse_id, qty, valuation_key, actor_user_id,
                        valuation_details, now,
                        "برای حفظ ترتیب FIFO، ارزش‌گذاری پس از تعیین تکلیف رویدادهای قبلی انجام می‌شود.",
                    )
                    valuation_pending = True
                else:
                    conn.execute("SAVEPOINT valuation_attempt")
                    try:
                        self._record_owned_valuation_movement(
                            conn, source, warehouse_id, -qty, "فروش", valuation_key,
                            actor_user_id, valuation_details, now, method_override=method,
                        )
                        conn.execute("RELEASE SAVEPOINT valuation_attempt")
                    except Exception as exc:
                        # Roll back only derived cost rows. Physical ledger rows and
                        # the unique external-event marker remain in this transaction.
                        conn.execute("ROLLBACK TO SAVEPOINT valuation_attempt")
                        conn.execute("RELEASE SAVEPOINT valuation_attempt")
                        self._enqueue_valuation_event(
                            conn, source, warehouse_id, qty, valuation_key, actor_user_id,
                            valuation_details, now, str(exc),
                        )
                        valuation_pending = True
            return {"source_id": str(source_id), "quantity": qty, "remaining": balance - qty,
                    "duplicate": False, "document_id": doc_id, "document_no": doc_no,
                    "ledger_id": ledger_id,
                    "valuation_status": "در انتظار ثبت" if valuation_pending else "ثبت‌شده"}

    def issue_sample_quantity(self, source_id, warehouse_id, warehouse_name, quantity,
                              sample_dispatch_no, sample_dispatch_id, sample_line_id,
                              customer_party_id, customer_name, actor_user_id,
                              idempotency_key=None, actor_user_name_snapshot=""):
        """Deduct sample goods from one traceable stock source, without a sale or money.

        The immutable movement is idempotent across the sales/inventory databases.
        It preserves the originating consignment, cargo owner and cargo mark snapshots.
        """
        qty = _qty(quantity, "مقدار نمونه")
        key = str(idempotency_key or "").strip()
        if not key:
            raise InventoryError("شناسه یکتای رویداد ارسال نمونه الزامی است.")
        with self.database.transaction() as conn:
            prior = conn.execute(
                "SELECT ledger_id FROM inventory_external_events WHERE external_event_id=?", (key,)
            ).fetchone()
            if prior:
                return {"source_id": str(source_id), "quantity": qty, "duplicate": True,
                        "ledger_id": str(prior["ledger_id"])}
            source = conn.execute(
                "SELECT * FROM inventory_sources WHERE id=? AND source_status='فعال'", (str(source_id),)
            ).fetchone()
            if not source:
                raise InventoryError("منبع موجودی انتخاب‌شده دیگر فعال نیست.")
            balance = self._state_balance(conn, source_id, warehouse_id, "قابل برداشت")
            if qty > balance:
                raise InventoryError("موجودی قابل برداشت این منبع برای ارسال نمونه کافی نیست؛ موجودی منفی مجاز نیست.")
            now = _now()
            reason = "ارسال نمونه کالا {} به {}".format(str(sample_dispatch_no), str(customer_name))
            doc_id, doc_no, now = self._new_document(conn, "حواله خروج", actor_user_id, reason)
            details_payload = {
                "movement_type": "sample_dispatch_out",
                "sample_dispatch_id": str(sample_dispatch_id),
                "sample_dispatch_no": str(sample_dispatch_no),
                "sample_line_id": str(sample_line_id),
                "customer_party_id": str(customer_party_id),
                "customer_name": str(customer_name),
                "actor_user_name_snapshot": str(actor_user_name_snapshot or "").strip(),
                "source_type": str(source["source_type"]),
                "owner_party_id": str(source["owner_party_id"] or ""),
                "owner_name": str(source["owner_name"] or ""),
                "supplier_party_id": str(source["supplier_party_id"] or ""),
                "supplier_name": str(source["supplier_name"] or ""),
                "consignment_id": str(source["consignment_id"] or ""),
                "consignment_no": str(source["consignment_no"] or ""),
                "cargo_mark": str(source["cargo_mark"] or ""),
                "grade": str(source["grade"] or ""),
                "reason": reason,
                "external_event_id": key,
            }
            details = json.dumps(details_payload, ensure_ascii=False)
            ledger_id = _id()
            conn.execute("""INSERT INTO inventory_ledger(
                id,source_id,warehouse_id,warehouse_name,document_id,event_type,quantity_delta,
                stock_state,occurred_at,actor_user_id,details_json
            ) VALUES(?,?,?,?,?,'ارسال نمونه کالا',?,'قابل برداشت',?,?,?)""",
                (ledger_id, str(source_id), str(warehouse_id), str(warehouse_name), doc_id,
                 str(-qty), now, str(actor_user_id), details))
            self._document_line(
                conn, doc_id, source, warehouse_id, warehouse_name, balance, -qty,
                "قابل برداشت", details=details_payload,
            )
            conn.execute("""INSERT INTO inventory_external_events(
                external_event_id,source_id,ledger_id,event_type,created_at
            ) VALUES(?,?,?,?,?)""",
                (key, str(source_id), ledger_id, "ارسال نمونه کالا", now))
            self._record_owned_valuation_movement(conn, source, warehouse_id, -qty, "مصرف نمونه",
                "sample-dispatch-valuation:{}".format(key), actor_user_id,
                {"sample_dispatch_id": str(sample_dispatch_id), "sample_dispatch_no": str(sample_dispatch_no),
                 "sample_line_id": str(sample_line_id), "reason": reason}, now)
            return {"source_id": str(source_id), "quantity": qty, "remaining": balance - qty,
                    "duplicate": False, "document_id": doc_id, "document_no": doc_no,
                    "ledger_id": ledger_id}

    def return_sale_quantity(self, source_id, warehouse_id, warehouse_name, quantity,
                             sales_return_no, sales_no, sales_line_id, customer_party_id,
                             customer_name, actor_user_id, stock_state="قرنطینه",
                             reason="", idempotency_key=None):
        """Restore returned goods to the original traceable source without rewriting history.

        The caller must validate the quantity against the confirmed sale allocation.
        This method adds one immutable positive ledger movement and is idempotent
        across the sales/inventory database boundary.
        """
        qty = _qty(quantity, "مقدار برگشتی")
        key = str(idempotency_key or "").strip()
        if not key:
            raise InventoryError("شناسه یکتای رویداد برگشت فروش الزامی است.")
        allowed_states = ("قابل برداشت", "قرنطینه", "ضایعات")
        if stock_state not in allowed_states:
            raise InventoryError("وضعیت کالای برگشتی معتبر نیست.")
        reason = normalize_persian_display(reason or "").strip()
        if len(reason) < 3:
            raise InventoryError("علت برگشت از فروش باید حداقل سه نویسه باشد.")
        with self.database.transaction() as conn:
            prior = conn.execute("""SELECT e.source_id, e.ledger_id, e.event_type,
                    l.quantity_delta, l.event_type AS ledger_event_type
                FROM inventory_external_events e
                LEFT JOIN inventory_ledger l ON l.id=e.ledger_id
                WHERE e.external_event_id=?""", (key,)).fetchone()
            if prior:
                prior_qty = Decimal(str(prior["quantity_delta"] or "0"))
                if (str(prior["source_id"] or "") != str(source_id)
                        or str(prior["event_type"] or "") != "برگشت از فروش"
                        or str(prior["ledger_event_type"] or "") != "برگشت از فروش"
                        or prior_qty != qty):
                    raise InventoryError("شناسه یکتای برگشت فروش قبلاً با اطلاعات متفاوت استفاده شده است.")
                return {"source_id": str(source_id), "quantity": qty, "duplicate": True,
                        "ledger_id": str(prior["ledger_id"])}
            source = conn.execute(
                "SELECT * FROM inventory_sources WHERE id=? AND source_status='فعال'", (str(source_id),)
            ).fetchone()
            if not source:
                raise InventoryError("منبع اصلی موجودی این فروش دیگر فعال نیست.")
            if str(source["product_id"]) == "":
                raise InventoryError("منبع موجودی برگشتی فاقد کالا است.")
            before = self._state_balance(conn, source_id, warehouse_id, stock_state)
            doc_id, doc_no, now = self._new_document(
                conn, "تعدیل", actor_user_id,
                "برگشت فروش {} از فاکتور {}: {}".format(sales_return_no, sales_no, reason)
            )
            details = {
                "movement_type": "sales_return_in", "sales_return_no": str(sales_return_no),
                "sales_no": str(sales_no), "sales_line_id": str(sales_line_id),
                "customer_party_id": str(customer_party_id), "customer_name": str(customer_name),
                "source_type": str(source["source_type"]), "owner_party_id": str(source["owner_party_id"]),
                "owner_name": str(source["owner_name"]), "cargo_mark": str(source["cargo_mark"]),
                "condition": stock_state, "reason": reason, "external_event_id": key,
            }
            ledger_id = _id()
            conn.execute("""INSERT INTO inventory_ledger(
                id,source_id,warehouse_id,warehouse_name,document_id,event_type,quantity_delta,
                stock_state,occurred_at,actor_user_id,details_json
            ) VALUES(?,?,?,?,?,'برگشت از فروش',?,?,?,?,?)""",
                (ledger_id, str(source_id), str(warehouse_id), str(warehouse_name), doc_id,
                 str(qty), stock_state, now, str(actor_user_id), json.dumps(details, ensure_ascii=False)))
            self._document_line(conn, doc_id, source, warehouse_id, warehouse_name,
                                before, qty, stock_state, details=details)
            conn.execute("""INSERT INTO inventory_external_events(
                external_event_id,source_id,ledger_id,event_type,created_at
            ) VALUES(?,?,?,?,?)""", (key, str(source_id), ledger_id, "برگشت از فروش", now))
            if str(source["source_type"] or "") != "امانی":
                original_rows = conn.execute("""SELECT event_key,quantity_delta,value_delta_minor,unit_cost_minor,details_json
                    FROM inventory_valuation_ledger WHERE event_type='فروش'
                    AND details_json LIKE ? AND details_json LIKE ? AND details_json LIKE ?
                    ORDER BY occurred_at DESC,event_key DESC""",
                    ('%"sales_line_id": "{}"%'.format(str(sales_line_id)),
                     '%"requested_source_id": "{}"%'.format(str(source_id)),
                     '%"sales_no": "{}"%'.format(str(sales_no)))).fetchall()
                original_qty = sum((abs(Decimal(str(item["quantity_delta"] or "0"))) for item in original_rows), Decimal("0"))
                original_value = sum((abs(int(item["value_delta_minor"] or 0)) for item in original_rows), 0)
                # Validate cumulative returns, not only the quantity of this one
                # return event. Different idempotency keys must not allow the same
                # sold quantity (or FIFO cost layer) to be returned more than once.
                prior_return_rows = conn.execute("""SELECT quantity_delta,value_delta_minor,details_json
                    FROM inventory_valuation_ledger WHERE event_type='برگشت فروش'
                    AND details_json LIKE ? AND details_json LIKE ?
                    ORDER BY occurred_at,event_key""",
                    ('%"sales_line_id": "{}"%'.format(str(sales_line_id)),
                     '%"sales_no": "{}"%'.format(str(sales_no)))).fetchall()
                # Quantity is returned to the source actually sold from, whereas
                # FIFO valuation rows may reference other cost-layer sources.
                # Validate physical source quantities separately from FIFO cost
                # layer quantities to avoid blocking a return of the second source.
                physical_rows = conn.execute(
                    "SELECT event_type,quantity_delta,details_json FROM inventory_ledger "
                    "WHERE source_id=? AND event_type IN ('فروش','برگشت از فروش')",
                    (str(source_id),),
                ).fetchall()
                physical_sold_qty = Decimal("0")
                physical_returned_qty = Decimal("0")
                for physical_row in physical_rows:
                    try:
                        physical_details = json.loads(physical_row["details_json"] or "{}")
                    except (TypeError, ValueError):
                        continue
                    if (str(physical_details.get("sales_line_id") or "") != str(sales_line_id)
                            or str(physical_details.get("sales_no") or "") != str(sales_no)):
                        continue
                    physical_delta = Decimal(str(physical_row["quantity_delta"] or "0"))
                    if physical_row["event_type"] == "فروش" and physical_delta < 0:
                        physical_sold_qty += -physical_delta
                    elif physical_row["event_type"] == "برگشت از فروش" and physical_delta > 0:
                        physical_returned_qty += physical_delta
                if physical_sold_qty <= 0 or physical_returned_qty > physical_sold_qty:
                    raise InventoryError("مقدار برگشتی تجمعی از مقدار همین منبع در فروش اصلی بیشتر است.")
                if original_qty <= 0:
                    raise InventoryError("برای برگشت، رویداد ارزش‌گذاری فروش اصلی پیدا نشد.")
                returned_by_layer = {}
                returned_value_by_layer = {}
                for prior_return in prior_return_rows:
                    try:
                        prior_return_details = json.loads(prior_return["details_json"] or "{}")
                    except (TypeError, ValueError):
                        prior_return_details = {}
                    layer_source = prior_return_details.get("fifo_return_layer_source_id")
                    if layer_source:
                        layer_key = str(layer_source)
                        returned_by_layer[layer_key] = returned_by_layer.get(layer_key, Decimal("0")) + Decimal(str(prior_return["quantity_delta"] or "0"))
                        returned_value_by_layer[layer_key] = returned_value_by_layer.get(layer_key, 0) + int(prior_return["value_delta_minor"] or 0)
                fifo_allocations = []
                for item in original_rows:
                    try:
                        prior_details = json.loads(item["details_json"] or "{}")
                    except (TypeError, ValueError):
                        prior_details = {}
                    if prior_details.get("fifo_allocations"):
                        fifo_allocations = prior_details["fifo_allocations"]
                        break
                if fifo_allocations:
                    if qty > original_qty:
                        raise InventoryError("مقدار برگشتی از مقدار ارزش‌گذاری‌شدهٔ فروش بیشتر است.")
                    remaining_return = qty
                    allocations_used = []
                    # Reverse the last-consumed FIFO layers first, after subtracting
                    # quantities already restored by earlier partial returns.
                    remaining_by_layer = {}
                    remaining_value_by_layer = {}
                    for allocation in fifo_allocations:
                        layer_source = str(allocation.get("source_id") or source_id)
                        layer_qty = Decimal(str(allocation.get("quantity") or "0"))
                        already_returned = returned_by_layer.get(layer_source, Decimal("0"))
                        available_layer_qty = max(Decimal("0"), layer_qty - already_returned)
                        remaining_by_layer[layer_source] = max(
                            remaining_by_layer.get(layer_source, Decimal("0")), available_layer_qty)
                        layer_value = int(allocation.get("cost_minor") or 0) - returned_value_by_layer.get(layer_source, 0)
                        remaining_value_by_layer[layer_source] = max(
                            remaining_value_by_layer.get(layer_source, 0), layer_value)
                    for allocation in reversed(fifo_allocations):
                        if remaining_return <= 0:
                            break
                        layer_source = str(allocation.get("source_id") or source_id)
                        layer_qty = remaining_by_layer.get(layer_source, Decimal("0"))
                        take = min(layer_qty, remaining_return)
                        if take > 0:
                            unit_cost = Decimal(str(allocation.get("unit_cost_minor") or "0"))
                            available_value = remaining_value_by_layer.get(layer_source, 0)
                            if take == layer_qty:
                                layer_cost = available_value
                            else:
                                layer_cost = int((Decimal(available_value) * take / layer_qty).quantize(
                                    Decimal("1"), rounding=__import__("decimal").ROUND_HALF_UP)) if layer_qty else 0
                            allocations_used.append((layer_source, take, unit_cost, layer_cost))
                            remaining_by_layer[layer_source] = layer_qty - take
                            remaining_value_by_layer[layer_source] = available_value - layer_cost
                            remaining_return -= take
                    if remaining_return > 0:
                        raise InventoryError("تخصیص لایه‌های FIFO برای برگشت کامل نیست؛ ابتدا دفتر بهای تمام‌شده را بررسی کنید.")
                    for idx, (layer_source_id, layer_qty, unit_cost, layer_cost) in enumerate(allocations_used):
                        return_details = {"sales_no": str(sales_no), "sales_return_no": str(sales_return_no),
                                          "sales_line_id": str(sales_line_id), "fifo_return_layer_source_id": str(layer_source_id)}
                        conn.execute("""INSERT OR IGNORE INTO inventory_valuation_ledger(
                            id,event_key,product_id,warehouse_id,source_id,event_type,quantity_delta,
                            value_delta_minor,unit_cost_minor,occurred_at,actor_user_id,details_json
                        ) VALUES(?,?,?,?,?,'برگشت فروش',?,?,?,?,?,?)""",
                            (_id(), "sales-return:{}:layer:{}".format(key, idx), str(source["product_id"]),
                             str(warehouse_id), str(layer_source_id), str(layer_qty), int(layer_cost),
                             str(unit_cost), now, str(actor_user_id), json.dumps(return_details, ensure_ascii=False)))
                else:
                    unit_cost = (Decimal(original_value) / original_qty
                                 if original_qty else Decimal(str(source["unit_cost_minor"] or 0)))
                    cost_minor = int((qty * unit_cost).quantize(Decimal("1"), rounding=__import__("decimal").ROUND_HALF_UP))
                    conn.execute("INSERT OR IGNORE INTO inventory_valuation_ledger(id,event_key,product_id,warehouse_id,source_id,event_type,quantity_delta,value_delta_minor,unit_cost_minor,occurred_at,actor_user_id,details_json) VALUES(?,?,?,?,?,'برگشت فروش',?,?,?,?,?,?)",
                        (_id(), "sales-return:" + key, str(source["product_id"]), str(warehouse_id), str(source_id), str(qty), cost_minor, str(unit_cost), now, str(actor_user_id), json.dumps({"sales_no": str(sales_no), "sales_return_no": str(sales_return_no), "sales_line_id": str(sales_line_id)}, ensure_ascii=False)))

                # A return explicitly classified as waste must not remain as a
                # positive carrying value in inventory. We first keep the normal
                # return valuation row (for source/FIFO reconciliation), then append
                # an equal and opposite valuation movement that reclassifies the
                # cost from inventory to waste expense. For consignment stock the
                # store does not own the asset, so no shop-owned valuation is posted.
                if stock_state == "ضایعات" and str(source["source_type"] or "") != "امانی":
                    return_prefix = "sales-return:" + key
                    waste_rows = conn.execute(
                        "SELECT * FROM inventory_valuation_ledger WHERE event_key=? OR "
                        "(event_key LIKE ? AND event_key NOT LIKE '%:purge-reversal:%') ORDER BY occurred_at,id",
                        (return_prefix, return_prefix + ":layer:%"),
                    ).fetchall()
                    for waste_row in waste_rows:
                        original_event_key = str(waste_row["event_key"] or "")
                        suffix = original_event_key[len("sales-return:"):]
                        waste_event_key = "sales-return-waste:" + suffix
                        if conn.execute("SELECT 1 FROM inventory_valuation_ledger WHERE event_key=?", (waste_event_key,)).fetchone():
                            continue
                        try:
                            waste_details = json.loads(waste_row["details_json"] or "{}")
                        except (TypeError, ValueError):
                            waste_details = {}
                        waste_details.update({
                            "sales_no": str(sales_no), "sales_return_no": str(sales_return_no),
                            "sales_line_id": str(sales_line_id), "stock_state": "ضایعات",
                            "waste_reclassification": True,
                            "reclassifies_valuation_event_key": original_event_key,
                            "reason": str(reason or "ضایعات ثبت‌شده هنگام برگشت از فروش"),
                        })
                        conn.execute("""INSERT OR IGNORE INTO inventory_valuation_ledger(
                            id,event_key,product_id,warehouse_id,source_id,event_type,quantity_delta,
                            value_delta_minor,unit_cost_minor,occurred_at,actor_user_id,details_json
                        ) VALUES(?,?,?,?,?,'ضایعات برگشت فروش',?,?,?,?,?,?)""",
                            (_id(), waste_event_key, str(waste_row["product_id"]), str(waste_row["warehouse_id"]),
                             str(waste_row["source_id"]), str(-Decimal(str(waste_row["quantity_delta"] or "0"))),
                             -int(waste_row["value_delta_minor"] or 0), str(waste_row["unit_cost_minor"] or "0"),
                             now, str(actor_user_id), json.dumps(waste_details, ensure_ascii=False)))
            return {"source_id": str(source_id), "quantity": qty, "remaining": before + qty,
                    "duplicate": False, "document_id": doc_id, "document_no": doc_no,
                    "ledger_id": ledger_id, "stock_state": stock_state}

    def reverse_sales_return_stock(self, sales_return_id, events, actor_user_id, reason,
                                   revision_key, sales_invoice_id="", sales_no=""):
        """Compensate inventory added by a return before purging its sales chain.

        The return's physical and valuation ledger entries remain immutable until the
        owner purge graph removes the entire chain. This compensating movement makes
        the *live balance* equal the pre-return state first. If returned stock was
        consumed by a later unrelated operation, the method fails closed.
        """
        reason = normalize_persian_display(reason or "").strip()
        if len(reason) < 12:
            raise InventoryError("برای برگشت موجودیِ زنجیرهٔ برگشت فروش، علت معتبر الزامی است.")
        revision_key = str(revision_key or "").strip()
        if not revision_key:
            raise InventoryError("شناسهٔ یکتای حذف زنجیره برگشت فروش الزامی است.")
        events = [dict(item) for item in (events or ())]
        if not events:
            return 0

        prepared = []
        batch_original_ledger_ids = set()
        existing_reversal_ledger_ids = set()
        with self.database.transaction() as conn:
            for event in events:
                event_id = str(event.get("id") or "").strip()
                if not event_id:
                    raise InventoryError("شناسهٔ رویداد برگشت فروش ناقص است؛ حذف زنجیره متوقف شد.")
                mapping = conn.execute(
                    "SELECT external_event_id,source_id,ledger_id,event_type FROM inventory_external_events WHERE external_event_id=?",
                    (event_id,),
                ).fetchone()
                if not mapping:
                    if str(event.get("status") or "") == "ثبت‌شده":
                        raise InventoryError("رویداد برگشت ثبت‌شده است اما گردش متناظر انبار پیدا نشد؛ حذف زنجیره متوقف شد.")
                    # A queued return which never reached inventory has no physical effect.
                    continue
                if str(mapping["event_type"] or "") != "برگشت از فروش":
                    raise InventoryError("نوع گردش انبارِ رویداد برگشت فروش با سند مبدأ برابر نیست.")
                original = conn.execute("SELECT * FROM inventory_ledger WHERE id=?", (str(mapping["ledger_id"] or ""),)).fetchone()
                source = conn.execute("SELECT * FROM inventory_sources WHERE id=?", (str(mapping["source_id"] or ""),)).fetchone()
                if not original or str(original["event_type"] or "") != "برگشت از فروش":
                    raise InventoryError("ردیف فیزیکی متناظر با برگشت فروش پیدا نشد یا نوع آن ناسازگار است.")
                if not source or str(source["source_status"] or "") != "فعال":
                    raise InventoryError("منبع موجودی برگشتی دیگر فعال نیست؛ برای جلوگیری از مغایرت حذف متوقف شد.")
                try:
                    payload = json.loads(event.get("payload_json") or "{}")
                except (TypeError, ValueError):
                    payload = {}
                try:
                    original_qty = Decimal(str(original["quantity_delta"] or "0"))
                    requested_qty = Decimal(str(payload.get("base_quantity") or original_qty))
                except Exception:
                    raise InventoryError("مقدار برگشت در دفتر انبار قابل خواندن نیست؛ حذف متوقف شد.")
                if original_qty <= 0 or original_qty != requested_qty:
                    raise InventoryError("مقدار رویداد برگشت با گردش انبار یکسان نیست؛ حذف متوقف شد.")
                if str(original["source_id"] or "") != str(payload.get("source_id") or mapping["source_id"] or ""):
                    raise InventoryError("منبع رویداد برگشت با منبع انبار برابر نیست؛ حذف متوقف شد.")
                event_sales_no = str(event.get("_chain_sales_no") or sales_no or "")
                event_payload_sales_no = str(payload.get("sales_no") or event_sales_no or "")
                if event_sales_no and event_payload_sales_no and event_payload_sales_no != event_sales_no:
                    raise InventoryError("رویداد برگشت به فاکتور مورد حذف تعلق ندارد؛ حذف متوقف شد.")
                event_sales_invoice_id = str(event.get("_chain_sales_invoice_id") or sales_invoice_id or "")
                reversal_external_id = "sales-return-chain-purge:{}:{}".format(revision_key, event_id)
                prior_reversal = conn.execute(
                    "SELECT e.ledger_id,e.source_id,e.event_type,l.quantity_delta,l.event_type AS ledger_event_type "
                    "FROM inventory_external_events e LEFT JOIN inventory_ledger l ON l.id=e.ledger_id "
                    "WHERE e.external_event_id=?", (reversal_external_id,),
                ).fetchone()
                if prior_reversal:
                    if (str(prior_reversal["source_id"] or "") != str(mapping["source_id"] or "")
                            or str(prior_reversal["event_type"] or "") != "برگشت زنجیره برگشت فروش"
                            or str(prior_reversal["ledger_event_type"] or "") != "برگشت زنجیره برگشت فروش"
                            or Decimal(str(prior_reversal["quantity_delta"] or "0")) != -original_qty):
                        raise InventoryError("شناسهٔ جبران برگشت فروش با سند دیگری تداخل دارد؛ حذف متوقف شد.")
                    existing_reversal_ledger_ids.add(str(prior_reversal["ledger_id"] or ""))
                    batch_original_ledger_ids.add(str(original["id"] or ""))
                    continue
                batch_original_ledger_ids.add(str(original["id"] or ""))
                return_id = str(event.get("reference_id") or event.get("_chain_sales_return_id")
                                or payload.get("return_id") or sales_return_id or "")
                prepared.append((event_id, reversal_external_id, dict(source), dict(original), original_qty,
                                 payload, return_id, event_sales_invoice_id, event_sales_no))

            # Preflight the whole return batch before writing any compensation. All
            # movements from this same return chain are exempt; unrelated later uses
            # of the source must be resolved first so deleting this chain cannot create
            # negative stock in another document.
            allowed_ledger_ids = set(batch_original_ledger_ids) | set(existing_reversal_ledger_ids)
            if prepared:
                source_ids = sorted({str(item[3]["source_id"] or "") for item in prepared})
                for source_id in source_ids:
                    chain_event_rows = conn.execute(
                        "SELECT id,occurred_at,details_json FROM inventory_ledger WHERE source_id=? ORDER BY occurred_at,id",
                        (source_id,),
                    ).fetchall()
                    prepared_by_original = {str(item[3]["id"]): item for item in prepared if str(item[3]["source_id"]) == source_id}
                    for row in chain_event_rows:
                        row_id = str(row["id"] or "")
                        if row_id in allowed_ledger_ids:
                            continue
                        # A previous attempt with the same stable revision key may already
                        # have written the compensating row before a process shutdown.
                        try:
                            detail = json.loads(row["details_json"] or "{}")
                        except (TypeError, ValueError):
                            detail = {}
                        if (str(detail.get("return_chain_purge_revision") or "") == revision_key
                                and str(detail.get("sales_return_id") or "")):
                            allowed_ledger_ids.add(row_id)
                            continue
                        for original_id, item in prepared_by_original.items():
                            original = item[3]
                            later = (str(row["occurred_at"] or "") > str(original["occurred_at"] or "")
                                     or (str(row["occurred_at"] or "") == str(original["occurred_at"] or "")
                                         and row_id > original_id))
                            if later:
                                raise InventoryError(
                                    "موجودی برگشتی پس از برگشت فروش در گردش بعدی استفاده شده است؛ "
                                    "برای جلوگیری از مغایرت موجودی، ابتدا اسناد بعدیِ همان منبع را تعیین تکلیف کنید."
                                )

            if not prepared:
                return 0
            doc_id, doc_no, now = self._new_document(
                conn, "تعدیل", actor_user_id,
                "برگشت جبران موجودی در حذف زنجیره فروش {} | {}".format(str(sales_invoice_id or sales_no), reason),
            )
            written = 0
            for (event_id, reversal_external_id, source, original, original_qty, payload,
                 return_id, event_sales_invoice_id, event_sales_no) in prepared:
                quantity = -original_qty
                details = {
                    "movement_type": "sales_return_chain_purge_out",
                    "sales_invoice_id": str(event_sales_invoice_id or sales_invoice_id or ""),
                    "sales_return_id": str(return_id or ""),
                    "sales_return_outbox_id": event_id,
                    "sales_return_no": str(payload.get("sales_return_no") or ""),
                    "sales_no": str(payload.get("sales_no") or event_sales_no or sales_no or ""),
                    "original_external_event_id": event_id,
                    "reverses_ledger_id": str(original["id"] or ""),
                    "return_chain_purge_revision": revision_key,
                    "reason": reason,
                }
                warehouse_id = str(original["warehouse_id"] or payload.get("warehouse_id") or "")
                warehouse_name = str(original["warehouse_name"] or payload.get("warehouse_name") or "")
                stock_state = str(original["stock_state"] or payload.get("stock_state") or "قرنطینه")
                before = self._state_balance(conn, source["id"], warehouse_id, stock_state)
                ledger_id = _id()
                conn.execute("""INSERT INTO inventory_ledger(
                    id,source_id,warehouse_id,warehouse_name,document_id,event_type,quantity_delta,
                    stock_state,occurred_at,actor_user_id,details_json
                ) VALUES(?,?,?,?,?,'برگشت زنجیره برگشت فروش',?,?,?,?,?)""",
                    (ledger_id, source["id"], warehouse_id, warehouse_name, doc_id, str(quantity),
                     stock_state, now, str(actor_user_id or ""), json.dumps(details, ensure_ascii=False)))
                self._document_line(conn, doc_id, source, warehouse_id, warehouse_name,
                                    before, quantity, stock_state, details=details)
                conn.execute("INSERT INTO inventory_external_events(external_event_id,source_id,ledger_id,event_type,created_at) VALUES(?,?,?,?,?)",
                             (reversal_external_id, source["id"], ledger_id, "برگشت زنجیره برگشت فروش", now))

                # Reverse exact immutable cost rows generated by this returned quantity.
                valuation_rows = conn.execute(
                    "SELECT * FROM inventory_valuation_ledger WHERE event_key=? OR "
                    "(event_key LIKE ? AND event_key NOT LIKE '%:purge-reversal:%') OR event_key=? OR "
                    "(event_key LIKE ? AND event_key NOT LIKE '%:purge-reversal:%') ORDER BY occurred_at,id",
                    ("sales-return:" + event_id, "sales-return:" + event_id + ":layer:%",
                     "sales-return-waste:" + event_id, "sales-return-waste:" + event_id + ":layer:%"),
                ).fetchall()
                for idx, valuation_row in enumerate(valuation_rows):
                    valuation_event_key = "sales-return:{}:layer:purge-reversal:{}:{}".format(event_id, revision_key, idx)
                    if conn.execute("SELECT 1 FROM inventory_valuation_ledger WHERE event_key=?", (valuation_event_key,)).fetchone():
                        continue
                    valuation_details = {
                        "sales_invoice_id": str(sales_invoice_id or ""),
                        "sales_return_id": str(return_id or ""),
                        "original_external_event_id": event_id,
                        "reverses_valuation_row_id": str(valuation_row["id"] or ""),
                        "reverses_valuation_event_key": str(valuation_row["event_key"] or ""),
                        "return_chain_purge_revision": revision_key,
                        "reason": reason,
                    }
                    conn.execute("""INSERT INTO inventory_valuation_ledger(
                        id,event_key,product_id,warehouse_id,source_id,event_type,quantity_delta,
                        value_delta_minor,unit_cost_minor,occurred_at,actor_user_id,details_json
                    ) VALUES(?,?,?, ?,?,'برگشت ارزش‌گذاری در حذف زنجیره برگشت فروش',?,?,?,?,?,?)""",
                        (_id(), valuation_event_key, str(valuation_row["product_id"] or ""),
                         str(valuation_row["warehouse_id"] or ""), str(valuation_row["source_id"] or ""),
                         str(-Decimal(str(valuation_row["quantity_delta"] or "0"))),
                         -int(valuation_row["value_delta_minor"] or 0),
                         str(valuation_row["unit_cost_minor"] or "0"), now, str(actor_user_id or ""),
                         json.dumps(valuation_details, ensure_ascii=False)))
                written += 1
            return written

    def register_stock_in(self, source_id, warehouse_id, warehouse_name, quantity,
                          actor_user_id, reason, quarantine=True):
        """Register an explicit incoming quantity against a selected traceable source.

        Incoming quantities with uncertain condition/origin default to quarantine so
        they cannot accidentally become sellable stock.
        """
        qty = _qty(quantity, "مقدار ورود")
        reason = normalize_persian_display(reason or "").strip()
        if len(reason) < 5:
            raise InventoryError("علت ورود کالا باید حداقل پنج نویسه باشد.")
        state = "قرنطینه" if quarantine else "قابل برداشت"
        event_type = "ثبت ورود کالا"
        with self.database.transaction() as conn:
            source = conn.execute(
                "SELECT * FROM inventory_sources WHERE id=? AND source_status='فعال'",
                (str(source_id),),
            ).fetchone()
            if not source:
                raise InventoryError("ردیف موجودی فعال پیدا نشد.")
            doc_id, doc_no, now = self._new_document(
                conn, "تعدیل", actor_user_id, "ورود کالا: " + reason
            )
            details = {"document_no": doc_no, "reason": reason,
                       "movement_type": "stock_in", "quarantine": bool(quarantine)}
            conn.execute("""INSERT INTO inventory_ledger(
                id,source_id,warehouse_id,warehouse_name,document_id,event_type,
                quantity_delta,stock_state,occurred_at,actor_user_id,details_json
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (_id(), str(source_id), str(warehouse_id), str(warehouse_name), doc_id,
                 event_type, str(qty), state, now, str(actor_user_id),
                 json.dumps(details, ensure_ascii=False)))
            before = self._state_balance(conn, source_id, warehouse_id, state) - qty
            self._document_line(conn, doc_id, source, warehouse_id, warehouse_name,
                                before, qty, state, details=details)
            self._record_owned_valuation_movement(conn, source, warehouse_id, qty, "ورود تعدیلی",
                "stock-in:{}".format(doc_id), actor_user_id,
                {"document_no": doc_no, "reason": reason, "quarantine": bool(quarantine)}, now)
        return {"id": doc_id, "document_no": doc_no, "quantity": qty,
                "stock_state": state, "quarantine": bool(quarantine)}

    def quarantine_stock(self, source_id, warehouse_id, warehouse_name, quantity,
                         actor_user_id, reason):
        """Move existing sellable stock into quarantine without losing provenance."""
        qty = _qty(quantity, "مقدار قرنطینه")
        reason = normalize_persian_display(reason or "").strip()
        if len(reason) < 5:
            raise InventoryError("علت انتقال به قرنطینه باید حداقل پنج نویسه باشد.")
        with self.database.transaction() as conn:
            source = conn.execute(
                "SELECT * FROM inventory_sources WHERE id=? AND source_status='فعال'",
                (str(source_id),),
            ).fetchone()
            if not source:
                raise InventoryError("ردیف موجودی فعال پیدا نشد.")
            available = self._state_balance(conn, source_id, warehouse_id, "قابل برداشت")
            if qty > available:
                raise InventoryError("مقدار قرنطینه از موجودی قابل برداشت بیشتر است.")
            doc_id, doc_no, now = self._new_document(
                conn, "تعدیل", actor_user_id, "انتقال به قرنطینه: " + reason
            )
            details = {"document_no": doc_no, "reason": reason,
                       "movement_type": "quarantine_transfer"}
            postings = (
                ("قابل برداشت", -qty, "خروج به قرنطینه"),
                ("قرنطینه", qty, "ثبت در قرنطینه"),
            )
            for state, delta, event_type in postings:
                conn.execute("""INSERT INTO inventory_ledger(
                    id,source_id,warehouse_id,warehouse_name,document_id,event_type,
                    quantity_delta,stock_state,occurred_at,actor_user_id,details_json
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                    (_id(), str(source_id), str(warehouse_id), str(warehouse_name), doc_id,
                     event_type, str(delta), state, now, str(actor_user_id),
                     json.dumps(details, ensure_ascii=False)))
                before = (available if state == "قابل برداشت" else
                          self._state_balance(conn, source_id, warehouse_id, state) - delta)
                self._document_line(conn, doc_id, source, warehouse_id, warehouse_name,
                                    before, delta, state, details=details)
        return {"id": doc_id, "document_no": doc_no, "quantity": qty,
                "from_state": "قابل برداشت", "to_state": "قرنطینه"}

    @staticmethod
    def _stage563_waste_state(value):
        """Normalize historical Persian/Arabic labels to their canonical state."""
        import unicodedata
        text = unicodedata.normalize("NFKC", str(value or ""))
        for char in ("\u200b", "\u200c", "\u200d", "\u200e", "\u200f",
                     "\u202a", "\u202b", "\u202c", "\u202d", "\u202e",
                     "\u2060", "\ufeff"):
            text = text.replace(char, "")
        text = text.replace("ي", "ی").replace("ك", "ک")
        text = " ".join(text.strip().split())
        compact = text.replace(" ", "")
        if compact.lower() in ("waste",) or compact in (
                "ضایعات", "ضایعاتبرگشتفروش", "ضایعاتبرگشتازفروش"):
            return "ضایعات"
        if compact in ("قرنطینه", "قرنطینهبرگشتفروش", "قرنطینهبرگشتازفروش"):
            return "قرنطینه"
        if compact.lower() in ("available", "sellable"):
            return "قابل برداشت"
        return text

    @staticmethod
    def _stage564_event_text(value):
        import unicodedata
        text = unicodedata.normalize("NFKC", str(value or ""))
        for char in ("\u200b", "\u200c", "\u200d", "\u200e", "\u200f",
                     "\u202a", "\u202b", "\u202c", "\u202d", "\u202e",
                     "\u2060", "\ufeff"):
            text = text.replace(char, "")
        return " ".join(text.replace("ي", "ی").replace("ك", "ک").strip().split())

    def _stage564_details_object(self, item):
        try:
            value = json.loads(item.get("details_json") or "{}")
        except (TypeError, ValueError):
            value = {}
        return value if isinstance(value, dict) else {}

    def _stage564_details_indicate_waste(self, details):
        details = details if isinstance(details, dict) else {}
        state_keys = ("condition", "stock_state", "disposition", "return_state",
                      "returned_condition", "waste_state", "condition_snapshot")
        for key in state_keys:
            if self._stage563_waste_state(details.get(key)) == "ضایعات":
                return True
        # Some older return snapshots kept the disposition only in their allocation array.
        for key in ("allocations", "return_allocations", "allocations_json", "dispositions"):
            raw = details.get(key)
            if isinstance(raw, str):
                try:
                    raw = json.loads(raw)
                except (TypeError, ValueError):
                    raw = []
            if isinstance(raw, dict):
                raw = list(raw.values())
            if isinstance(raw, (list, tuple)):
                for allocation in raw:
                    if isinstance(allocation, dict):
                        for state_key in state_keys:
                            if self._stage563_waste_state(allocation.get(state_key)) == "ضایعات":
                                return True
        return False

    def _stage564_is_waste_balance_row(self, item):
        """True only for a ledger posting which belongs to the non-sellable waste bucket.

        A legacy manual write-off's negative source posting is deliberately not
        classified as waste inventory; it is handled once by the write-off migration.
        Return rows, mismatch snapshots, and both sides of prior waste transfers do
        belong to this canonical bucket and must be netted together by source+warehouse.
        """
        event_text = self._stage564_event_text(item.get("event_type"))
        compact_event = event_text.replace(" ", "")
        # The "ثبت ضایعات" row is always the source-side write-off, never the
        # positive waste bucket. Its matching positive row is a separate posting.
        if compact_event in ("ثبتضایعات", "ثبتضایعاتکالا", "ثبتضایعاتانبار"):
            return False
        state = self._stage563_waste_state(item.get("stock_state"))
        if state == "ضایعات":
            return True
        details = self._stage564_details_object(item)
        if compact_event in ("برگشتازفروش", "برگشتفروش") and self._stage564_details_indicate_waste(details):
            return True
        movement = self._stage564_event_text(details.get("movement_type")).casefold()
        if movement in (
            "legacy_return_waste_transfer", "legacy_waste_balance_transfer",
            "move_legacy_waste_balances_to_warehouse", "legacy_waste_stock_migration",
        ):
            return True
        # Future/legacy implementations may name transfer events differently while
        # preserving the same structured condition and source/destination trace.
        if ("ضایعات" in event_text and any(token in event_text for token in ("انتقال", "ورود", "خروج"))
                and (details.get("target_warehouse_id") or details.get("source_warehouse_id")
                     or self._stage564_details_indicate_waste(details))):
            return True
        return False

    def _stage564_waste_balance(self, conn, source_id, warehouse_id):
        rows = conn.execute(
            "SELECT id,source_id,warehouse_id,event_type,quantity_delta,stock_state,details_json "
            "FROM inventory_ledger WHERE source_id=? AND warehouse_id=? ORDER BY occurred_at,id",
            (str(source_id), str(warehouse_id)),
        ).fetchall()
        total = Decimal("0")
        for raw in rows:
            item = dict(raw)
            if self._stage564_is_waste_balance_row(item):
                try:
                    total += Decimal(str(item.get("quantity_delta") or "0"))
                except Exception:
                    continue
        return total

    def _stage563_completed_legacy_waste_transfers(self, rows, waste_warehouse_id):
        """Identify a prior paired waste transfer per ledger row, not per whole source.

        The second return value is retained for compatibility with earlier patch code,
        but callers must not use it to suppress an entire source/warehouse forever.
        """
        target_id = str(waste_warehouse_id or "")
        inbound_by_document = {}
        normalized = [dict(raw) for raw in rows]
        for item in normalized:
            if str(item.get("warehouse_id") or "") != target_id:
                continue
            try:
                qty = Decimal(str(item.get("quantity_delta") or "0"))
            except Exception:
                continue
            if qty <= 0 or self._stage563_waste_state(item.get("stock_state")) != "ضایعات":
                continue
            document_id = str(item.get("document_id") or "")
            source_id = str(item.get("source_id") or "")
            if source_id and document_id:
                inbound_by_document.setdefault((source_id, document_id), []).append(qty)
        completed_out_ids = set()
        for item in normalized:
            source_id = str(item.get("source_id") or "")
            warehouse_id = str(item.get("warehouse_id") or "")
            document_id = str(item.get("document_id") or "")
            if not source_id or not warehouse_id or warehouse_id == target_id or not document_id:
                continue
            try:
                qty = Decimal(str(item.get("quantity_delta") or "0"))
            except Exception:
                continue
            if qty >= 0:
                continue
            details = self._stage564_details_object(item)
            event_text = self._stage564_event_text(item.get("event_type"))
            movement = self._stage564_event_text(details.get("movement_type")).casefold()
            looks_like_transfer_out = (
                self._stage563_waste_state(item.get("stock_state")) == "ضایعات"
                or "legacy_return_waste_transfer" in movement
                or "legacy_waste_balance_transfer" in movement
                or "move_legacy_waste_balances_to_warehouse" in movement
                or "انتقال ضایعات" in event_text
                or "ورود ضایعات" in event_text
            )
            if not looks_like_transfer_out:
                continue
            incoming = inbound_by_document.get((source_id, document_id), ())
            if any(in_qty == -qty for in_qty in incoming):
                completed_out_ids.add(str(item.get("id") or ""))
        return completed_out_ids, set()

    def preview_legacy_waste_records(self, waste_warehouse_id):
        """Read-only full preview of unrepresented historical waste balances."""
        target_id = str(waste_warehouse_id or "").strip()
        if not target_id:
            raise InventoryError("انبار سیستمی ضایعات مشخص نیست.")
        rows = [dict(row) for row in self.database.connection.execute(
            """SELECT id,source_id,warehouse_id,warehouse_name,document_id,event_type,
                      quantity_delta,stock_state,occurred_at,actor_user_id,details_json
               FROM inventory_ledger ORDER BY occurred_at,id"""
        ).fetchall()]
        markers = {str(row[0]) for row in self.database.connection.execute(
            "SELECT external_event_id FROM inventory_external_events "
            "WHERE external_event_id LIKE 'stage563-waste:writeoff:%' "
            "OR external_event_id LIKE 'stage564-waste:writeoff:%'"
        ).fetchall()}
        completed_out_ids, _unused_completed_sources = self._stage563_completed_legacy_waste_transfers(rows, target_id)
        source_ids = {str(row[0]) for row in self.database.connection.execute(
            "SELECT id FROM inventory_sources"
        ).fetchall()}
        represented_writeoff_pairs = set()
        for candidate in rows:
            if str(candidate.get("warehouse_id") or "") != target_id:
                continue
            try:
                candidate_qty = Decimal(str(candidate.get("quantity_delta") or "0"))
            except Exception:
                continue
            candidate_source = str(candidate.get("source_id") or "")
            candidate_doc = str(candidate.get("document_id") or "")
            if candidate_source and candidate_doc and candidate_qty > 0 and self._stage564_is_waste_balance_row(candidate):
                represented_writeoff_pairs.add((candidate_source, candidate_doc))
        writeoffs = []
        raw_writeoff_count = 0
        unresolved_source_count = 0
        for item in rows:
            event_text = self._stage564_event_text(item.get("event_type"))
            compact_event = event_text.replace(" ", "")
            details = self._stage564_details_object(item)
            try:
                qty = Decimal(str(item.get("quantity_delta") or "0"))
            except Exception:
                continue
            if compact_event not in ("ثبتضایعات", "ثبتضایعاتکالا", "ثبتضایعاتانبار") or qty >= 0:
                continue
            raw_writeoff_count += 1
            item_id = str(item.get("id") or "")
            source_id = str(item.get("source_id") or "")
            document_id = str(item.get("document_id") or "")
            if item_id in completed_out_ids:
                continue
            marker = "stage563-waste:writeoff:{}".format(item_id)
            if marker in markers or "stage564-waste:writeoff:{}".format(item_id) in markers:
                continue
            claimed_target = str(details.get("waste_warehouse_id") or "").strip()
            if claimed_target == target_id and (source_id, document_id) in represented_writeoff_pairs:
                continue
            if claimed_target and claimed_target != target_id and claimed_target != "":
                # A stale/mismatched target claim is not silently treated as completed.
                unresolved_source_count += 1
                continue
            if source_id not in source_ids:
                unresolved_source_count += 1
                continue
            writeoffs.append((item, details, -qty, marker))

        return_balances = {}
        raw_return_waste_count = 0
        for item in rows:
            if not self._stage564_is_waste_balance_row(item):
                continue
            source_id = str(item.get("source_id") or "")
            old_warehouse_id = str(item.get("warehouse_id") or "")
            if not old_warehouse_id or old_warehouse_id == target_id:
                continue
            if not source_id:
                # Do not silently drop a positive historical waste row without a source key.
                try:
                    if Decimal(str(item.get("quantity_delta") or "0")) > 0:
                        unresolved_source_count += 1
                except Exception:
                    unresolved_source_count += 1
                continue
            event_text = self._stage564_event_text(item.get("event_type"))
            details = self._stage564_details_object(item)
            if (event_text.replace(" ", "") in ("برگشتازفروش", "برگشتفروش")
                    and self._stage564_details_indicate_waste(details)):
                raw_return_waste_count += 1
            key = (source_id, old_warehouse_id)
            bucket = return_balances.setdefault(key, {
                "source_id": source_id,
                "warehouse_id": old_warehouse_id,
                "warehouse_name": str(item.get("warehouse_name") or ""),
                "balance": Decimal("0"),
            })
            try:
                bucket["balance"] += Decimal(str(item.get("quantity_delta") or "0"))
            except Exception:
                continue
        movable = []
        for key, bucket in return_balances.items():
            balance = bucket["balance"]
            if balance <= 0:
                continue
            if bucket["source_id"] not in source_ids:
                unresolved_source_count += 1
                continue
            movable.append((key, balance, bucket["warehouse_name"]))
        current_waste_rows = self.list_balances(include_zero=False, stock_state="ضایعات")
        current_waste_quantity = sum((Decimal(str(row.get("balance") or "0")) for row in current_waste_rows), Decimal("0"))
        return {
            "legacy_writeoff_count": len(writeoffs),
            "legacy_writeoff_quantity": sum((entry[2] for entry in writeoffs), Decimal("0")),
            "legacy_return_balance_count": len(movable),
            "legacy_return_balance_quantity": sum((entry[1] for entry in movable), Decimal("0")),
            "total_count": len(writeoffs) + len(movable),
            "raw_writeoff_count": raw_writeoff_count,
            "raw_return_waste_count": raw_return_waste_count,
            "unresolved_source_count": unresolved_source_count,
            "visible_waste_row_count": len(current_waste_rows),
            "visible_waste_quantity": current_waste_quantity,
        }

    def reconcile_legacy_waste_records(self, waste_warehouse_id, waste_warehouse_name,
                                       actor_user_id="system", reason="سامان‌دهی سوابق ضایعات قدیمی"):
        """Idempotently create the missing physical waste postings without rewriting history.

        The key correction over Stage563 is that waste balances are netted by
        canonical source+warehouse, across every historical spelling of stock_state.
        A prior transfer no longer suppresses all later waste rows for that source.
        Existing out/in transfer legs reduce the current balance naturally, preventing
        both double-counting and lost post-transfer waste records.
        """
        target_id = str(waste_warehouse_id or "").strip()
        target_name = normalize_persian_display(waste_warehouse_name or "").strip()
        reason = normalize_persian_display(reason or "").strip()
        if not target_id or not target_name:
            raise InventoryError("انبار سیستمی ضایعات مشخص نیست.")
        if len(reason) < 5:
            raise InventoryError("علت سامان‌دهی سوابق ضایعات باید حداقل پنج نویسه باشد.")
        with self.database.transaction() as conn:
            rows = [dict(row) for row in conn.execute(
                """SELECT id,source_id,warehouse_id,warehouse_name,document_id,event_type,
                          quantity_delta,stock_state,occurred_at,actor_user_id,details_json
                   FROM inventory_ledger ORDER BY occurred_at,id"""
            ).fetchall()]
            markers = {str(row[0]) for row in conn.execute(
                "SELECT external_event_id FROM inventory_external_events "
                "WHERE external_event_id LIKE 'stage563-waste:writeoff:%' "
                "OR external_event_id LIKE 'stage564-waste:writeoff:%'"
            ).fetchall()}
            completed_out_ids, _unused_completed_sources = self._stage563_completed_legacy_waste_transfers(rows, target_id)
            source_ids = {str(row[0]) for row in conn.execute("SELECT id FROM inventory_sources").fetchall()}
            represented_writeoff_pairs = set()
            for candidate in rows:
                if str(candidate.get("warehouse_id") or "") != target_id:
                    continue
                try:
                    candidate_qty = Decimal(str(candidate.get("quantity_delta") or "0"))
                except Exception:
                    continue
                candidate_source = str(candidate.get("source_id") or "")
                candidate_doc = str(candidate.get("document_id") or "")
                if candidate_source and candidate_doc and candidate_qty > 0 and self._stage564_is_waste_balance_row(candidate):
                    represented_writeoff_pairs.add((candidate_source, candidate_doc))
            writeoffs = []
            unresolved = []
            for item in rows:
                event_text = self._stage564_event_text(item.get("event_type"))
                compact_event = event_text.replace(" ", "")
                if compact_event not in ("ثبتضایعات", "ثبتضایعاتکالا", "ثبتضایعاتانبار"):
                    continue
                try:
                    qty = Decimal(str(item.get("quantity_delta") or "0"))
                except Exception:
                    continue
                if qty >= 0:
                    continue
                details = self._stage564_details_object(item)
                item_id = str(item.get("id") or "")
                source_id = str(item.get("source_id") or "")
                document_id = str(item.get("document_id") or "")
                if item_id in completed_out_ids:
                    continue
                marker = "stage564-waste:writeoff:{}".format(item_id)
                if marker in markers or "stage563-waste:writeoff:{}".format(item_id) in markers:
                    continue
                claimed_target = str(details.get("waste_warehouse_id") or "").strip()
                if claimed_target == target_id and (source_id, document_id) in represented_writeoff_pairs:
                    continue
                if claimed_target and claimed_target != target_id:
                    unresolved.append(("writeoff-target", item_id))
                    continue
                if source_id not in source_ids:
                    unresolved.append(("writeoff", item_id))
                    continue
                writeoffs.append((item, details, -qty, marker))

            balances = {}
            orphan_waste_rows = 0
            for item in rows:
                if not self._stage564_is_waste_balance_row(item):
                    continue
                source_id = str(item.get("source_id") or "")
                old_warehouse_id = str(item.get("warehouse_id") or "")
                if not old_warehouse_id or old_warehouse_id == target_id:
                    continue
                if not source_id:
                    try:
                        if Decimal(str(item.get("quantity_delta") or "0")) > 0:
                            orphan_waste_rows += 1
                    except Exception:
                        orphan_waste_rows += 1
                    continue
                key = (source_id, old_warehouse_id)
                bucket = balances.setdefault(key, {
                    "source_id": source_id,
                    "warehouse_id": old_warehouse_id,
                    "warehouse_name": str(item.get("warehouse_name") or ""),
                    "balance": Decimal("0"),
                })
                try:
                    bucket["balance"] += Decimal(str(item.get("quantity_delta") or "0"))
                except Exception:
                    continue
            balance_moves = []
            for key, bucket in balances.items():
                if bucket["balance"] <= 0:
                    continue
                if bucket["source_id"] not in source_ids:
                    unresolved.append(key)
                    continue
                balance_moves.append((key, bucket["balance"], bucket["warehouse_name"]))
            if orphan_waste_rows:
                unresolved.extend(("waste-row-without-source", str(index)) for index in range(orphan_waste_rows))
            if unresolved:
                raise InventoryError("{} سابقهٔ ضایعات به منبع موجودی قابل ردیابی متصل نیست؛ هیچ تغییری ثبت نشد. ابتدا گزارش عیب‌یابی را بررسی کنید.".format(len(unresolved)))
            if not writeoffs and not balance_moves:
                return {"moved_writeoff_events": 0, "moved_return_balances": 0,
                        "moved_quantity": Decimal("0"), "document_no": ""}
            doc_id, doc_no, now = self._new_document(
                conn, "انتقال", actor_user_id,
                "{}؛ سامان‌دهی سوابق ضایعات تاریخی (Stage564)".format(reason),
            )
            moved_writeoffs = 0
            moved_balances = 0
            moved_quantity = Decimal("0")
            for item, details, qty, marker in writeoffs:
                source_id = str(item["source_id"])
                source = conn.execute("SELECT * FROM inventory_sources WHERE id=?", (source_id,)).fetchone()
                if not source:
                    raise InventoryError("منبع یکی از سوابق ثبت ضایعات پیدا نشد؛ عملیات به‌طور کامل لغو شد.")
                before = self._stage564_waste_balance(conn, source_id, target_id)
                new_ledger_id = _id()
                migration_details = dict(details or {})
                migration_details.update({
                    "movement_type": "stage564_legacy_waste_writeoff",
                    "legacy_waste_record_id": str(item.get("id") or ""),
                    "legacy_document_id": str(item.get("document_id") or ""),
                    "reason": reason, "condition": "ضایعات", "stock_state": "ضایعات",
                    "non_sellable": True, "reconciled_by_stage": "Stage564",
                })
                conn.execute("""INSERT INTO inventory_ledger(
                    id,source_id,warehouse_id,warehouse_name,document_id,event_type,quantity_delta,
                    stock_state,occurred_at,actor_user_id,details_json
                ) VALUES(?,?,?,?,?,'بازیابی سوابق ضایعات قدیمی',?,'ضایعات',?,?,?)""",
                    (new_ledger_id, source_id, target_id, target_name, doc_id,
                     str(qty), now, str(actor_user_id or "system"), json.dumps(migration_details, ensure_ascii=False)))
                self._document_line(conn, doc_id, source, target_id, target_name, before, qty,
                                    "ضایعات", details=migration_details)
                conn.execute("""INSERT INTO inventory_external_events(
                    external_event_id,source_id,ledger_id,event_type,created_at
                ) VALUES(?,?,?,?,?)""",
                    (marker, source_id, new_ledger_id, "بازیابی سابقه ضایعات قدیمی", now))
                markers.add(marker)
                moved_writeoffs += 1
                moved_quantity += qty
            for key, qty, old_warehouse_name in balance_moves:
                source_id, old_warehouse_id = key
                if qty <= 0 or old_warehouse_id == target_id:
                    continue
                source = conn.execute("SELECT * FROM inventory_sources WHERE id=?", (source_id,)).fetchone()
                if not source:
                    raise InventoryError("منبع یکی از مانده‌های ضایعات پیدا نشد؛ عملیات به‌طور کامل لغو شد.")
                old_before = qty
                target_before = self._stage564_waste_balance(conn, source_id, target_id)
                common = {
                    "movement_type": "stage564_legacy_waste_balance_transfer",
                    "source_warehouse_id": old_warehouse_id,
                    "source_warehouse_name": old_warehouse_name,
                    "target_warehouse_id": target_id, "target_warehouse_name": target_name,
                    "reason": reason, "condition": "ضایعات", "stock_state": "ضایعات",
                    "non_sellable": True, "reconciled_by_stage": "Stage564",
                }
                out_details = dict(common, transfer_side="out")
                in_details = dict(common, transfer_side="in")
                out_id, in_id = _id(), _id()
                conn.execute("""INSERT INTO inventory_ledger(
                    id,source_id,warehouse_id,warehouse_name,document_id,event_type,quantity_delta,
                    stock_state,occurred_at,actor_user_id,details_json
                ) VALUES(?,?,?,?,?,'انتقال ماندهٔ ضایعات به انبار مستقل',?,'ضایعات',?,?,?)""",
                    (out_id, source_id, old_warehouse_id, old_warehouse_name, doc_id,
                     str(-qty), now, str(actor_user_id or "system"), json.dumps(out_details, ensure_ascii=False)))
                conn.execute("""INSERT INTO inventory_ledger(
                    id,source_id,warehouse_id,warehouse_name,document_id,event_type,quantity_delta,
                    stock_state,occurred_at,actor_user_id,details_json
                ) VALUES(?,?,?,?,?,'ورود ماندهٔ ضایعات به انبار مستقل',?,'ضایعات',?,?,?)""",
                    (in_id, source_id, target_id, target_name, doc_id,
                     str(qty), now, str(actor_user_id or "system"), json.dumps(in_details, ensure_ascii=False)))
                self._document_line(conn, doc_id, source, old_warehouse_id, old_warehouse_name,
                                    old_before, -qty, "ضایعات", details=out_details)
                self._document_line(conn, doc_id, source, target_id, target_name,
                                    target_before, qty, "ضایعات", details=in_details)
                marker = "stage564-waste:balance:{}:{}:{}".format(doc_id, source_id, old_warehouse_id)
                conn.execute("""INSERT INTO inventory_external_events(
                    external_event_id,source_id,ledger_id,event_type,created_at
                ) VALUES(?,?,?,?,?)""",
                    (marker, source_id, in_id, "انتقال ماندهٔ ضایعات قدیمی", now))
                moved_balances += 1
                moved_quantity += qty
        return {"moved_writeoff_events": moved_writeoffs, "moved_return_balances": moved_balances,
                "moved_quantity": moved_quantity, "document_no": doc_no}

    def diagnose_waste_history(self, waste_warehouse_id=""):
        """Read-only counts used to diagnose invisible legacy waste records."""
        target_id = str(waste_warehouse_id or "").strip()
        rows = [dict(row) for row in self.database.connection.execute(
            "SELECT id,source_id,warehouse_id,event_type,quantity_delta,stock_state,details_json "
            "FROM inventory_ledger ORDER BY occurred_at,id"
        ).fetchall()]
        raw_writeoffs = 0
        raw_return_waste = 0
        unknown_waste_events = 0
        for item in rows:
            event_text = self._stage564_event_text(item.get("event_type"))
            compact_event = event_text.replace(" ", "")
            details = self._stage564_details_object(item)
            try:
                qty = Decimal(str(item.get("quantity_delta") or "0"))
            except Exception:
                qty = Decimal("0")
            if compact_event in ("ثبتضایعات", "ثبتضایعاتکالا", "ثبتضایعاتانبار") and qty < 0:
                raw_writeoffs += 1
            if compact_event in ("برگشتازفروش", "برگشتفروش") and self._stage564_details_indicate_waste(details):
                raw_return_waste += 1
            if ("ضایعات" in event_text or "waste" in event_text.casefold()) and not self._stage564_is_waste_balance_row(item):
                unknown_waste_events += 1
        try:
            visible_rows = self.list_balances(include_zero=False, stock_state="ضایعات")
        except Exception:
            visible_rows = []
        visible_quantity = sum((Decimal(str(row.get("balance") or "0")) for row in visible_rows), Decimal("0"))
        preview = self.preview_legacy_waste_records(target_id) if target_id else {
            "total_count": 0, "legacy_writeoff_count": 0, "legacy_return_balance_count": 0,
            "unresolved_source_count": 0,
        }
        return {
            "ledger_row_count": len(rows),
            "visible_waste_row_count": len(visible_rows),
            "visible_waste_quantity": visible_quantity,
            "raw_writeoff_count": raw_writeoffs,
            "raw_return_waste_count": raw_return_waste,
            "unknown_waste_event_count": unknown_waste_events,
            "legacy_writeoff_count": preview.get("legacy_writeoff_count", 0),
            "legacy_return_balance_count": preview.get("legacy_return_balance_count", 0),
            "unresolved_source_count": preview.get("unresolved_source_count", 0),
            "pending_legacy_total_count": preview.get("total_count", 0),
        }

    def record_waste(self, source_id, warehouse_id, warehouse_name, quantity,
                     actor_user_id, reason, stock_state="قرنطینه",
                     waste_warehouse_id="", waste_warehouse_name=""):
        """Record waste as a required two-sided move to the dedicated waste warehouse.

        This API deliberately refuses the pre-Stage563 write-off-only behavior:
        accepting a missing destination would create another historical record that
        subtracts sellable stock while leaving no visible waste balance.
        """
        qty = _qty(quantity, "مقدار ضایعات")
        reason = normalize_persian_display(reason or "").strip()
        if len(reason) < 5:
            raise InventoryError("علت ثبت ضایعات باید حداقل پنج نویسه باشد.")
        state = self._stage563_waste_state(stock_state or "قرنطینه")
        if state not in ("قابل برداشت", "قرنطینه"):
            raise InventoryError("وضعیت موجودی برای ثبت ضایعات معتبر نیست.")
        waste_warehouse_id = str(waste_warehouse_id or "").strip()
        waste_warehouse_name = normalize_persian_display(waste_warehouse_name or "").strip()
        if not waste_warehouse_id or not waste_warehouse_name:
            raise InventoryError("انبار مستقل ضایعات پیدا نشد؛ ثبت ضایعات بدون مقصد انجام نمی‌شود.")
        if str(warehouse_id) == waste_warehouse_id:
            raise InventoryError("برای ثبت ضایعات، ردیف مبدأ باید از انبار قابل برداشت/قرنطینه انتخاب شود.")
        with self.database.transaction() as conn:
            source = conn.execute(
                "SELECT * FROM inventory_sources WHERE id=? AND source_status='فعال'",
                (str(source_id),),
            ).fetchone()
            if not source:
                raise InventoryError("ردیف موجودی فعال پیدا نشد.")
            balance = self._state_balance(conn, source_id, warehouse_id, state)
            if qty > balance:
                raise InventoryError("مقدار ضایعات از مانده انتخاب‌شده بیشتر است.")
            doc_id, doc_no, now = self._new_document(
                conn, "انتقال", actor_user_id, "ثبت ضایعات و انتقال به انبار ضایعات: " + reason
            )
            base_details = {
                "document_no": doc_no, "reason": reason, "movement_type": "waste",
                "written_off_from": state, "condition": "ضایعات", "stock_state": "ضایعات",
                "waste_warehouse_id": waste_warehouse_id,
                "waste_warehouse_name": waste_warehouse_name, "non_sellable": True,
            }
            out_details = dict(base_details, transfer_side="out")
            in_details = dict(base_details, transfer_side="in")
            out_id, in_id = _id(), _id()
            conn.execute("""INSERT INTO inventory_ledger(
                id,source_id,warehouse_id,warehouse_name,document_id,event_type,
                quantity_delta,stock_state,occurred_at,actor_user_id,details_json
            ) VALUES(?,?,?,?,?,'ثبت ضایعات',?,?,?,?,?)""",
                (out_id, str(source_id), str(warehouse_id), str(warehouse_name), doc_id,
                 str(-qty), state, now, str(actor_user_id), json.dumps(out_details, ensure_ascii=False)))
            conn.execute("""INSERT INTO inventory_ledger(
                id,source_id,warehouse_id,warehouse_name,document_id,event_type,
                quantity_delta,stock_state,occurred_at,actor_user_id,details_json
            ) VALUES(?,?,?,?,?,'ورود به انبار ضایعات',?,'ضایعات',?,?,?)""",
                (in_id, str(source_id), waste_warehouse_id, waste_warehouse_name, doc_id,
                 str(qty), now, str(actor_user_id), json.dumps(in_details, ensure_ascii=False)))
            conn.execute("""INSERT INTO inventory_external_events(
                external_event_id,source_id,ledger_id,event_type,created_at
            ) VALUES(?,?,?,?,?)""",
                ("stage564-waste:writeoff:{}".format(out_id), str(source_id), in_id,
                 "ثبت ضایعات به انبار مستقل", now))
            self._document_line(conn, doc_id, source, warehouse_id, warehouse_name,
                                balance, -qty, state, details=out_details)
            waste_before = self._state_balance(conn, source_id, waste_warehouse_id, "ضایعات") - qty
            self._document_line(conn, doc_id, source, waste_warehouse_id, waste_warehouse_name,
                                waste_before, qty, "ضایعات", details=in_details)
            # Keep the existing accounting policy: owned-stock cost is written off,
            # while the physical waste quantity remains traceable but non-sellable.
            self._record_owned_valuation_movement(
                conn, source, warehouse_id, -qty, "ثبت ضایعات", "waste:" + str(doc_id),
                actor_user_id, out_details, now)
        return {"id": doc_id, "document_no": doc_no, "quantity": qty,
                "stock_state": "ضایعات", "warehouse_id": waste_warehouse_id,
                "warehouse_name": waste_warehouse_name, "remaining": balance - qty}

    def adjust(self, source_id, warehouse_id, warehouse_name, signed_quantity, actor_user_id, reason, quarantine=False):
        raw=to_standard_digits(str(signed_quantity)).replace("٬", "").replace(",", "").strip()
        try: qty=Decimal(raw)
        except Exception: raise InventoryError("مقدار تعدیل معتبر نیست.")
        if not qty.is_finite() or qty==0: raise InventoryError("مقدار تعدیل نباید صفر باشد.")
        reason=normalize_persian_display(reason or "").strip()
        if len(reason)<5: raise InventoryError("علت تعدیل باید حداقل پنج نویسه باشد.")
        with self.database.transaction() as conn:
            source=conn.execute("SELECT id FROM inventory_sources WHERE id=? AND source_status='فعال'",(str(source_id),)).fetchone()
            if not source: raise InventoryError("ردیف موجودی فعال پیدا نشد.")
            if qty<0 and -qty>self._balance(conn,source_id,warehouse_id): raise InventoryError("تعدیل منفی از مانده موجودی بیشتر است.")
            doc_id,doc_no,now=self._new_document(conn,"تعدیل",actor_user_id,reason)
            event="ورود تعدیلی قرنطینه" if qty>0 and quarantine else ("ورود تعدیلی" if qty>0 else "خروج تعدیلی")
            state = "قرنطینه" if qty>0 and quarantine else "قابل برداشت"
            conn.execute("INSERT INTO inventory_ledger(id,source_id,warehouse_id,warehouse_name,document_id,event_type,quantity_delta,stock_state,occurred_at,actor_user_id,details_json) VALUES(?,?,?,?,?,?,?,?,?,?,?)",(_id(),str(source_id),str(warehouse_id),str(warehouse_name),doc_id,event,str(qty),state,now,str(actor_user_id),json.dumps({"reason":reason,"quarantine":bool(quarantine)},ensure_ascii=False)))
            source = conn.execute("SELECT * FROM inventory_sources WHERE id=?", (str(source_id),)).fetchone()
            before = self._state_balance(conn, source_id, warehouse_id, state) - qty
            self._document_line(conn, doc_id, source, warehouse_id, warehouse_name, before, qty, state, details={"reason": reason})
            source_row = conn.execute("SELECT * FROM inventory_sources WHERE id=?", (str(source_id),)).fetchone()
            valuation_event = "تعدیل مثبت" if qty > 0 else "تعدیل منفی"
            self._record_owned_valuation_movement(conn, source_row, warehouse_id, qty, valuation_event,
                "stock-adjustment:{}".format(doc_id), actor_user_id,
                {"document_no": doc_no, "reason": reason, "quarantine": bool(quarantine)}, now)
        return {"id":doc_id,"document_no":doc_no,"quantity":qty,"quarantine":bool(quarantine)}

    def register_purchase_source(self, purchase_id, purchase_no, line, supplier_party_id, supplier_name,
                                 warehouse_id, warehouse_name, actor_user_id, purchase_date="",
                                 purchase_created_at=""):
        """Register one confirmed owned-purchase line as an idempotent stock source.

        The stable source_line_id key prevents duplicate stock on retries after a
        partial cross-database synchronization failure.
        """
        line_id = str(line.get("id") or "").strip()
        if not line_id:
            raise InventoryError("شناسه ردیف خرید برای ثبت موجودی الزامی است.")
        qty = _qty(line.get("base_quantity"), "مقدار پایه خرید")
        base_cost_minor = int(line.get("net_tax_basis_minor") or 0)
        capitalized_freight_minor = int(line.get("capitalized_freight_minor") or 0)
        if base_cost_minor < 0 or capitalized_freight_minor < 0:
            raise InventoryError("بهای خرید و سهم سرمایه‌ای هزینه حمل نمی‌توانند منفی باشند.")
        net_cost_minor = base_cost_minor + capitalized_freight_minor
        unit_cost_minor = Decimal(net_cost_minor) / qty
        source_line_ref = "purchase:{}".format(line_id)
        with self.database.transaction() as conn:
            existing = conn.execute("SELECT id FROM inventory_sources WHERE source_line_id=?",
                                    (source_line_ref,)).fetchone()
            if existing:
                conn.execute("""UPDATE inventory_sources
                    SET source_document_date=CASE WHEN source_document_date='' THEN ? ELSE source_document_date END,
                        source_document_created_at=CASE WHEN source_document_created_at='' THEN ? ELSE source_document_created_at END
                    WHERE id=?""",
                    (str(purchase_date or ""), str(purchase_created_at or ""), str(existing["id"])))
                return str(existing["id"])
            source_id, now = _id(), _now()
            conn.execute("""INSERT INTO inventory_sources(
                id,source_line_id,consignment_id,consignment_no,owner_party_id,owner_name,
                product_id,product_code,product_name,cargo_mark,grade,warehouse_id,warehouse_name,
                base_unit_id,base_unit_name,opening_quantity,created_at,source_status,
                source_type,source_document_id,source_document_no,supplier_party_id,supplier_name,
                source_document_date,source_document_created_at,unit_cost_minor
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'فعال','خرید',?,?,?,?,?,?,?)""",
                (source_id, source_line_ref, "PURCHASE:" + str(purchase_id), "", "",
                 "موجودی متعلق به فروشگاه", str(line["product_id"]), str(line.get("product_code") or ""),
                 str(line["product_name"]), str(line.get("cargo_mark") or ""), "", str(warehouse_id), str(warehouse_name),
                 str(line["base_unit_id"]), str(line["base_unit_name"]), str(qty), now,
                 str(purchase_id), str(purchase_no), str(supplier_party_id), str(supplier_name),
                 str(purchase_date or ""), str(purchase_created_at or now), str(unit_cost_minor)))
            details = json.dumps({
                "purchase_id": str(purchase_id), "purchase_no": str(purchase_no),
                "supplier_party_id": str(supplier_party_id), "supplier_name": str(supplier_name),
                "purchase_line_id": line_id,
            }, ensure_ascii=False)
            conn.execute("""INSERT INTO inventory_ledger(
                id,source_id,warehouse_id,warehouse_name,document_id,event_type,quantity_delta,
                stock_state,occurred_at,actor_user_id,details_json
            ) VALUES(?,?,?,?,NULL,'ورود از خرید',?,'قابل برداشت',?,?,?)""",
                (_id(), source_id, str(warehouse_id), str(warehouse_name), str(qty), now,
                 str(actor_user_id), details))
            valuation_event_key = "purchase:{}".format(line_id)
            conn.execute("""INSERT OR IGNORE INTO inventory_valuation_ledger(
                id,event_key,product_id,warehouse_id,source_id,event_type,quantity_delta,
                value_delta_minor,unit_cost_minor,occurred_at,actor_user_id,details_json
            ) VALUES(?,?,?,?,?,'خرید',?,?,?,?,?,?)""",
                (_id(), valuation_event_key, str(line["product_id"]), str(warehouse_id), source_id,
                 str(qty), net_cost_minor,
                 str(unit_cost_minor), now, str(actor_user_id), json.dumps({"purchase_no": str(purchase_no), "purchase_line_id": line_id,
                     "base_cost_minor": base_cost_minor, "capitalized_freight_minor": capitalized_freight_minor}, ensure_ascii=False)))
            return source_id

    def return_purchase_quantity(self, source_id, warehouse_id, warehouse_name, quantity,
                                 purchase_return_no, actor_user_id, reason, idempotency_key=None,
                                 return_date="", return_created_at="", return_credit_minor=0):
        """Remove purchased stock for a confirmed supplier return; never go negative."""
        qty = _qty(quantity, "مقدار برگشتی")
        reason = normalize_persian_display(reason or "").strip()
        if len(reason) < 3:
            raise InventoryError("علت برگشت خرید را وارد کنید.")
        with self.database.transaction() as conn:
            if idempotency_key:
                prior_event = conn.execute("""SELECT e.source_id, e.ledger_id, e.event_type,
                        l.quantity_delta, l.event_type AS ledger_event_type
                    FROM inventory_external_events e
                    LEFT JOIN inventory_ledger l ON l.id=e.ledger_id
                    WHERE e.external_event_id=?""", (str(idempotency_key),)).fetchone()
                if prior_event:
                    prior_qty = Decimal(str(prior_event["quantity_delta"] or "0"))
                    if (str(prior_event["source_id"] or "") != str(source_id)
                            or str(prior_event["event_type"] or "") != "برگشت خرید"
                            or str(prior_event["ledger_event_type"] or "") != "برگشت به فروشنده"
                            or prior_qty != -qty):
                        raise InventoryError("شناسه یکتای برگشت خرید قبلاً با اطلاعات متفاوت استفاده شده است.")
                    return {"source_id": str(source_id), "quantity": qty, "duplicate": True,
                            "ledger_id": str(prior_event["ledger_id"])}
            source = conn.execute("""SELECT * FROM inventory_sources
                WHERE id=? AND source_status='فعال' AND source_type='خرید'""", (str(source_id),)).fetchone()
            if not source:
                raise InventoryError("منبع موجودی خرید پیدا نشد.")
            available = self._balance(conn, source_id, warehouse_id)
            if qty > available:
                raise InventoryError("موجودی خریداری‌شده برای برگشت کافی نیست؛ خروج بیش از موجودی مجاز نیست.")
            now = _now()
            details = json.dumps({
                "purchase_no": source["source_document_no"],
                "purchase_return_no": str(purchase_return_no),
                "purchase_return_date": str(return_date or now[:10]),
                "purchase_return_created_at": str(return_created_at or now),
                "reason": reason, "supplier_name": source["supplier_name"],
            }, ensure_ascii=False)
            ledger_id = _id()
            conn.execute("""INSERT INTO inventory_ledger(
                id,source_id,warehouse_id,warehouse_name,document_id,event_type,quantity_delta,
                stock_state,occurred_at,actor_user_id,details_json
            ) VALUES(?,?,?,?,NULL,'برگشت به فروشنده',?,'قابل برداشت',?,?,?)""",
                (ledger_id, str(source_id), str(warehouse_id), str(warehouse_name), str(-qty),
                 now, str(actor_user_id), details))
            if idempotency_key:
                conn.execute("INSERT INTO inventory_external_events(external_event_id,source_id,ledger_id,event_type,created_at) VALUES(?,?,?,?,?)",
                             (str(idempotency_key), str(source_id), ledger_id, "برگشت خرید", now))
            method_row = conn.execute("SELECT setting_value FROM inventory_valuation_settings WHERE setting_key='method'").fetchone()
            method = str(method_row[0]) if method_row else "میانگین موزون متحرک"
            if method != "FIFO":
                pool = conn.execute("""SELECT decimal_sum(quantity_delta) quantity,
                    COALESCE(SUM(value_delta_minor),0) value_minor FROM inventory_valuation_ledger
                    WHERE product_id=? AND warehouse_id=? AND event_type<>'تغییر روش ارزش‌گذاری'""",
                    (str(source["product_id"]), str(warehouse_id))).fetchone()
                pool_qty = Decimal(str(pool["quantity"] or "0"))
                pool_value = int(pool["value_minor"] or 0)
                if pool_qty <= 0 or qty > pool_qty or pool_value <= 0:
                    raise InventoryError("بهای میانگین معتبر برای برگشت خرید وجود ندارد؛ برگشت لغو شد.")
                unit_cost = Decimal(pool_value) / pool_qty
            else:
                unit_cost = Decimal(str(source["unit_cost_minor"] or 0))
                if unit_cost <= 0:
                    raise InventoryError("بهای لایهٔ FIFO برای برگشت خرید معتبر نیست؛ برگشت لغو شد.")
            cost_minor = int((qty * unit_cost).quantize(Decimal("1"), rounding=__import__("decimal").ROUND_HALF_UP))
            variance = int(cost_minor) - int(Decimal(str(source["unit_cost_minor"] or 0)) * qty)
            return_credit_minor = int(return_credit_minor or 0)
            if return_credit_minor < 0:
                raise InventoryError("مبلغ برگشت خرید نمی‌تواند منفی باشد.")
            # Compare inventory carrying cost with the supplier's net credit;
            # input VAT is handled separately by the payable journal.
            variance = int(cost_minor) - return_credit_minor
            valuation_details = {"purchase_return_no": str(purchase_return_no),
                                 "method": method, "valuation_cost_minor": cost_minor,
                                 "return_credit_minor": return_credit_minor,
                                 "source_purchase_cost_minor": int(Decimal(str(source["unit_cost_minor"] or 0)) * qty),
                                 "cost_variance_minor": variance}
            conn.execute("INSERT OR IGNORE INTO inventory_valuation_ledger(id,event_key,product_id,warehouse_id,source_id,event_type,quantity_delta,value_delta_minor,unit_cost_minor,occurred_at,actor_user_id,details_json) VALUES(?,?,?,?,?,'برگشت خرید',?,?,?,?,?,?)",
                (_id(), "purchase-return:" + str(idempotency_key or purchase_return_no), str(source["product_id"]), str(warehouse_id), str(source_id), str(-qty), -cost_minor, str(unit_cost), now, str(actor_user_id), json.dumps(valuation_details, ensure_ascii=False)))
            return {"source_id": str(source_id), "quantity": qty, "remaining": available - qty, "duplicate": False}

    def return_consignment_quantity(self, source_id, quantity, return_no, actor_user_id,
                                    reason, idempotency_key=None, occurred_at=None):
        """Post a consignment return from available stock across the source's warehouses."""
        qty = _qty(quantity, "مقدار عودت")
        reason = normalize_persian_display(reason or "").strip()
        if len(reason) < 3:
            raise InventoryError("علت عودت بار را وارد کنید.")
        with self.database.transaction() as conn:
            if idempotency_key:
                prior = conn.execute("SELECT 1 FROM inventory_external_events WHERE external_event_id LIKE ? LIMIT 1",
                                     (str(idempotency_key) + ":%",)).fetchone()
                if prior:
                    return {"duplicate": True, "quantity": qty}
            source = conn.execute("SELECT * FROM inventory_sources WHERE id=? AND source_status='فعال' AND source_type='امانی'", (str(source_id),)).fetchone()
            if not source:
                raise InventoryError("منبع موجودی امانی برای عودت پیدا نشد.")
            rows = conn.execute("""SELECT warehouse_id, MIN(warehouse_name) AS warehouse_name,
                decimal_sum(quantity_delta) AS balance FROM inventory_ledger
                WHERE source_id=? AND stock_state='قابل برداشت' GROUP BY warehouse_id""", (str(source_id),)).fetchall()
            balances = [(str(row["warehouse_id"]), str(row["warehouse_name"]), Decimal(str(row["balance"] or "0")))
                        for row in rows if Decimal(str(row["balance"] or "0")) > 0]
            available = sum((item[2] for item in balances), Decimal("0"))
            if qty > available:
                raise InventoryError("موجودی قابل برداشت برای عودت کافی نیست.")
            now = occurred_at or _now()
            remaining = qty
            for warehouse_id, warehouse_name, balance in balances:
                if remaining <= 0:
                    break
                deduction = min(balance, remaining)
                details = json.dumps({"consignment_no":source["consignment_no"],"consignment_return_no":str(return_no),
                    "return_created_at":now,"reason":reason,"owner_name":source["owner_name"],
                    "product_name":source["product_name"],"warehouse_name":warehouse_name},ensure_ascii=False)
                ledger_id=_id()
                conn.execute("""INSERT INTO inventory_ledger(id,source_id,warehouse_id,warehouse_name,document_id,event_type,
                    quantity_delta,stock_state,occurred_at,actor_user_id,details_json)
                    VALUES(?,?,?,?,NULL,'عودت به صاحب بار',?,'قابل برداشت',?,?,?)""",
                    (ledger_id,str(source_id),warehouse_id,warehouse_name,str(-deduction),now,str(actor_user_id),details))
                if idempotency_key:
                    conn.execute("INSERT INTO inventory_external_events(external_event_id,source_id,ledger_id,event_type,created_at) VALUES(?,?,?,?,?)",
                        ("{}:{}".format(idempotency_key, warehouse_id),str(source_id),ledger_id,"عودت محموله",now))
                remaining -= deduction
            return {"duplicate":False,"quantity":qty,"remaining":available-qty}

    def reverse_consignment_return(self, return_no, actor_user_id, reason, idempotency_key=None,
                                   require_match=True):
        """Reverse a previously posted consignment return without deleting history."""
        reason = normalize_persian_display(reason or "").strip()
        if len(reason) < 3:
            raise InventoryError("علت ابطال عودت باید حداقل سه نویسه باشد.")
        now = _now()
        restored = 0
        with self.database.transaction() as conn:
            original_rows = conn.execute(
                "SELECT * FROM inventory_ledger WHERE event_type='عودت به صاحب بار' ORDER BY occurred_at,id"
            ).fetchall()
            matches = []
            for row in original_rows:
                try:
                    details = json.loads(row["details_json"] or "{}")
                except (TypeError, ValueError):
                    details = {}
                if str(details.get("consignment_return_no") or "") == str(return_no):
                    matches.append((row, details))
            if not matches and require_match:
                raise InventoryError("گردش موجودی مربوط به این سند عودت پیدا نشد؛ ابطال انجام نشد.")
            for original, details in matches:
                external_key = "reverse:{}:{}".format(return_no, original["id"])
                if idempotency_key:
                    external_key = "{}:{}".format(idempotency_key, original["id"])
                    prior = conn.execute("SELECT 1 FROM inventory_external_events WHERE external_event_id=?",
                                         (external_key,)).fetchone()
                    if prior:
                        continue
                quantity = Decimal(str(original["quantity_delta"] or "0"))
                if quantity >= 0:
                    continue
                reversal_details = dict(details)
                reversal_details.update({"reversed_return_no": str(return_no),
                                         "original_ledger_id": original["id"],
                                         "reason": reason, "movement_type": "reverse_consignment_return"})
                ledger_id = _id()
                conn.execute("""INSERT INTO inventory_ledger(
                    id,source_id,warehouse_id,warehouse_name,document_id,event_type,
                    quantity_delta,stock_state,occurred_at,actor_user_id,details_json
                ) VALUES(?,?,?,?,NULL,'ابطال عودت به صاحب بار',?,?,?, ?,?)""",
                    (ledger_id, original["source_id"], original["warehouse_id"], original["warehouse_name"],
                     str(-quantity), original["stock_state"], now, str(actor_user_id),
                     json.dumps(reversal_details, ensure_ascii=False)))
                conn.execute("""INSERT INTO inventory_external_events(
                    external_event_id,source_id,ledger_id,event_type,created_at
                ) VALUES(?,?,?,?,?)""", (external_key, original["source_id"], ledger_id,
                                         "ابطال عودت محموله", now))
                restored += 1
        return {"reversed_entries": restored, "return_no": str(return_no)}

    def summary(self):
        """Aggregate real ledger balances by product, owner, warehouse and state."""
        grouped = {}
        for row in self.list_balances(include_zero=False):
            key = (row["product_id"], row["owner_party_id"], row["warehouse_id"], row["stock_state"])
            if key not in grouped:
                grouped[key] = {
                    "product_id": row["product_id"], "product_name": row["product_name"],
                    "base_unit_name": row["base_unit_name"], "owner_party_id": row["owner_party_id"],
                    "owner_name": row["owner_name"], "warehouse_id": row["warehouse_id"],
                    "warehouse_name": row["warehouse_name"], "stock_state": row["stock_state"],
                    "balance": Decimal("0"),
                }
            grouped[key]["balance"] += row["balance"]
        return list(grouped.values())

    def close(self):
        self.database.close()
