"""ثبت محموله‌های امانی و رسید تحویل صاحب بار.

This module records consignment receipts without making inventory or accounting
postings. Stage 8 will consume confirmed receipt lines to create inventory lots.
"""
import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from rasme_kasebi_persian.core.jalali import jalali_to_gregorian
from .persian_text import normalize_persian_display, to_standard_digits, to_standard_decimal_text, search_matches
from .numbering import jalali_date_key
from .fiscal_lock import guard_document, guard_payload

SCHEMA_VERSION = 8
TRANSPORT_LEGS = ("to_depot", "depot_to_warehouse")
TRANSPORT_LABELS = {
    "to_depot": "مسیر اول: محل بار تا باربری",
    "depot_to_warehouse": "مسیر دوم: باربری تا انبار",
}


class ConsignmentValidationError(ValueError):
    """خطای اعتبارسنجی رسید محموله امانی."""


class ConsignmentRecoveryRequired(ConsignmentValidationError):
    """A cross-database posting failed and its inventory compensation failed too."""

    def __init__(self, posting_error, compensation_error):
        self.posting_error = posting_error
        self.compensation_error = compensation_error
        super(ConsignmentRecoveryRequired, self).__init__(
            "ثبت گردش موجودی ناموفق بود و جبران خودکار نیز کامل نشد. "
            "سند در وضعیت «نیازمند رسیدگی» نگه داشته شد. "
            "خطای ثبت: {} | خطای جبران: {}".format(posting_error, compensation_error)
        )


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _id():
    return str(uuid.uuid4())


def _decimal(value, label, allow_zero=False, optional=False):
    raw = to_standard_digits(str("" if value is None else value)).replace(",", "").replace("٬", "").replace("٫", ".").strip()
    if not raw and optional:
        return None
    try:
        result = Decimal(raw)
    except (InvalidOperation, TypeError):
        raise ConsignmentValidationError("مقدار «{}» معتبر نیست.".format(label))
    if not result.is_finite() or result < 0 or (not allow_zero and result == 0):
        raise ConsignmentValidationError("مقدار «{}» باید {} باشد.".format(
            label, "صفر یا بزرگ‌تر" if allow_zero else "بزرگ‌تر از صفر"
        ))
    return result


def _amount_integer(value, label, optional=False):
    number = _decimal(value, label, allow_zero=True, optional=optional)
    if number is None:
        return 0
    if number != number.to_integral_value():
        raise ConsignmentValidationError("«{}» باید عدد صحیح در واحد پول پایه باشد.".format(label))
    return int(number)


def _jalali_parts(text):
    raw = to_standard_digits(str(text or "")).strip().replace("-", "/").replace(".", "/")
    parts = raw.split("/")
    if len(parts) != 3:
        raise ConsignmentValidationError("تاریخ محموله را به‌شکل سال/ماه/روز شمسی وارد کنید.")
    try:
        year, month, day = [int(item) for item in parts]
        gregorian = jalali_to_gregorian(year, month, day)
    except Exception:
        raise ConsignmentValidationError("تاریخ شمسی محموله معتبر نیست.")
    return "{:04d}/{:02d}/{:02d}".format(year, month, day), gregorian.isoformat()


def _base_weight_factor(unit):
    """Return kg-to-base-unit factor for known mass units; otherwise None."""
    name = str((unit or {}).get("name") or "").strip()
    symbol = str((unit or {}).get("symbol") or "").strip()
    if name in ("گرم",) or symbol in ("گرم", "g"):
        return Decimal("1000")
    if name in ("کیلوگرم",) or symbol in ("کیلو", "kg"):
        return Decimal("1")
    if name in ("تن",) or symbol in ("تن", "t"):
        return Decimal("0.001")
    return None


def _decimal_text(value):
    if value is None:
        return None
    return format(Decimal(value).normalize(), "f")


class ConsignmentDatabase(object):
    """SQLite database dedicated to consignment receipts and their audit trail."""

    def __init__(self, path):
        self.path = str(path)
        if self.path != ":memory:":
            parent = os.path.dirname(os.path.abspath(self.path))
            if parent and not os.path.isdir(parent):
                os.makedirs(parent)
        self.connection = sqlite3.connect(
            self.path, timeout=20, isolation_level=None, check_same_thread=False
        )
        self.connection.row_factory = sqlite3.Row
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
                raise RuntimeError("ساختار پایگاه محموله از نسخه برنامه جدیدتر است.")
            conn.execute("""CREATE TABLE IF NOT EXISTS schema_migrations(
                version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL, description TEXT NOT NULL
            )""")
            if current < 1:
                conn.execute("""CREATE TABLE IF NOT EXISTS consignments(
                    id TEXT PRIMARY KEY,
                    document_no TEXT NOT NULL UNIQUE,
                    jalali_date TEXT NOT NULL,
                    gregorian_date TEXT NOT NULL,
                    owner_party_id TEXT NOT NULL,
                    owner_name_snapshot TEXT NOT NULL,
                    owner_identity_snapshot TEXT NOT NULL DEFAULT '',
                    warehouse_id TEXT NOT NULL,
                    warehouse_name_snapshot TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('پیش‌نویس','تأییدشده','لغوشده')),
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    created_by_user_id TEXT NOT NULL,
                    updated_by_user_id TEXT NOT NULL,
                    confirmed_at TEXT,
                    confirmed_by_user_id TEXT,
                    cancelled_at TEXT,
                    cancelled_by_user_id TEXT,
                    cancellation_reason TEXT NOT NULL DEFAULT ''
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_consignments_date_status ON consignments(gregorian_date,status)")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_consignments_owner ON consignments(owner_party_id,gregorian_date)")
                conn.execute("""CREATE TABLE IF NOT EXISTS consignment_lines(
                    id TEXT PRIMARY KEY,
                    consignment_id TEXT NOT NULL,
                    line_no INTEGER NOT NULL,
                    product_id TEXT NOT NULL,
                    product_number INTEGER NOT NULL,
                    product_code_snapshot TEXT NOT NULL DEFAULT '',
                    product_name_snapshot TEXT NOT NULL,
                    cargo_mark TEXT NOT NULL DEFAULT '',
                    grade TEXT NOT NULL DEFAULT '',
                    delivery_unit_id TEXT NOT NULL,
                    delivery_unit_name_snapshot TEXT NOT NULL,
                    delivery_unit_dimension_snapshot TEXT NOT NULL,
                    delivered_quantity TEXT NOT NULL,
                    conversion_mode TEXT NOT NULL CHECK(conversion_mode IN ('ثابت','متغیر')),
                    factor_to_base_snapshot TEXT,
                    base_unit_id TEXT NOT NULL,
                    base_unit_name_snapshot TEXT NOT NULL,
                    base_unit_dimension_snapshot TEXT NOT NULL,
                    base_quantity TEXT NOT NULL,
                    gross_weight_kg TEXT,
                    container_weight_kg TEXT,
                    net_weight_kg TEXT,
                    notes TEXT NOT NULL DEFAULT '',
                    UNIQUE(consignment_id,line_no),
                    FOREIGN KEY(consignment_id) REFERENCES consignments(id) ON DELETE RESTRICT
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_consignment_lines_product ON consignment_lines(product_id)")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_consignment_lines_mark ON consignment_lines(cargo_mark)")
                conn.execute("""CREATE TABLE IF NOT EXISTS consignment_transport_costs(
                    id TEXT PRIMARY KEY,
                    consignment_id TEXT NOT NULL,
                    leg_code TEXT NOT NULL CHECK(leg_code IN ('to_depot','depot_to_warehouse')),
                    calculation_mode TEXT NOT NULL CHECK(calculation_mode IN ('مبلغ ثابت','درصد')),
                    input_value TEXT NOT NULL,
                    calculation_basis INTEGER NOT NULL DEFAULT 0,
                    total_amount INTEGER NOT NULL CHECK(total_amount >= 0),
                    actual_payer_type TEXT NOT NULL CHECK(actual_payer_type IN ('فروشگاه','صاحب بار')),
                    bearer_mode TEXT NOT NULL CHECK(bearer_mode IN ('فروشگاه','صاحب بار','مشترک')),
                    allocation_mode TEXT NOT NULL DEFAULT 'درصد' CHECK(allocation_mode IN ('درصد','مبلغ ثابت')),
                    owner_share_percent TEXT NOT NULL DEFAULT '0',
                    shop_share_percent TEXT NOT NULL DEFAULT '0',
                    owner_share_amount INTEGER NOT NULL DEFAULT 0 CHECK(owner_share_amount >= 0),
                    shop_share_amount INTEGER NOT NULL DEFAULT 0 CHECK(shop_share_amount >= 0),
                    notes TEXT NOT NULL DEFAULT '', 
                    UNIQUE(consignment_id,leg_code),
                    FOREIGN KEY(consignment_id) REFERENCES consignments(id) ON DELETE RESTRICT
                )""")
                conn.execute("""CREATE TABLE IF NOT EXISTS consignment_audit(
                    id TEXT PRIMARY KEY,
                    consignment_id TEXT NOT NULL,
                    occurred_at TEXT NOT NULL,
                    actor_user_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    details_json TEXT NOT NULL DEFAULT '{}',
                    FOREIGN KEY(consignment_id) REFERENCES consignments(id) ON DELETE RESTRICT
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_consignment_audit_doc_time ON consignment_audit(consignment_id,occurred_at,id)")
                conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_consignment_audit_no_update
                    BEFORE UPDATE ON consignment_audit BEGIN SELECT RAISE(ABORT,'consignment audit is immutable'); END""")
                conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_consignment_audit_no_delete
                    BEFORE DELETE ON consignment_audit BEGIN SELECT RAISE(ABORT,'consignment audit is immutable'); END""")
                conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_consignment_no_hard_delete
                    BEFORE DELETE ON consignments BEGIN SELECT RAISE(ABORT,'consignments cannot be physically deleted'); END""")
                conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_consignment_line_delete_draft_only
                    BEFORE DELETE ON consignment_lines
                    WHEN (SELECT status FROM consignments WHERE id=OLD.consignment_id) <> 'پیش‌نویس'
                    BEGIN SELECT RAISE(ABORT,'confirmed consignment lines cannot be physically deleted'); END""")
                conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_consignment_transport_delete_draft_only
                    BEFORE DELETE ON consignment_transport_costs
                    WHEN (SELECT status FROM consignments WHERE id=OLD.consignment_id) <> 'پیش‌نویس'
                    BEGIN SELECT RAISE(ABORT,'confirmed consignment transport costs cannot be physically deleted'); END""")
                conn.execute(
                    "INSERT INTO schema_migrations(version,applied_at,description) VALUES(1,?,?)",
                    (now_text, "ثبت محموله امانی، ردیف‌های بار، هزینه دو مسیر حمل و ممیزی تغییرناپذیر"),
                )
                conn.execute("PRAGMA user_version=1")
                current = 1
            if current < 2:
                # Existing lines remain explicitly uncontracted after migration.
                columns = {row[1] for row in conn.execute("PRAGMA table_info(consignment_lines)").fetchall()}
                for column, definition in (
                    ("commission_mode", "TEXT NOT NULL DEFAULT 'بدون قرارداد'"),
                    ("commission_value", "TEXT NOT NULL DEFAULT ''"),
                    ("commission_unit_id", "TEXT NOT NULL DEFAULT ''"),
                    ("commission_unit_name_snapshot", "TEXT NOT NULL DEFAULT ''"),
                    ("commission_factor_to_base_snapshot", "TEXT NOT NULL DEFAULT ''"),
                ):
                    if column not in columns:
                        conn.execute("ALTER TABLE consignment_lines ADD COLUMN {} {}".format(column, definition))
                conn.execute("INSERT INTO schema_migrations(version,applied_at,description) VALUES(2,?,?)",
                             (now_text, "ثبت شرایط حق‌العمل هر قلم بار؛ سوابق قدیمی بدون قرارداد می‌مانند"))
                conn.execute("PRAGMA user_version=2")

            if current < 3:
                conn.execute("""CREATE TABLE IF NOT EXISTS consignment_returns(
                    id TEXT PRIMARY KEY, document_no TEXT NOT NULL UNIQUE, consignment_id TEXT NOT NULL,
                    owner_party_id TEXT NOT NULL, owner_name_snapshot TEXT NOT NULL, jalali_date TEXT NOT NULL,
                    gregorian_date TEXT NOT NULL, occurred_at TEXT NOT NULL, status TEXT NOT NULL,
                    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, created_by_user_id TEXT NOT NULL,
                    FOREIGN KEY(consignment_id) REFERENCES consignments(id) ON DELETE RESTRICT)""")
                conn.execute("""CREATE TABLE IF NOT EXISTS consignment_return_lines(
                    id TEXT PRIMARY KEY, return_id TEXT NOT NULL, consignment_line_id TEXT NOT NULL,
                    product_name_snapshot TEXT NOT NULL, cargo_mark_snapshot TEXT NOT NULL DEFAULT '',
                    delivery_unit_name_snapshot TEXT NOT NULL, returned_delivery_quantity TEXT NOT NULL,
                    base_unit_name_snapshot TEXT NOT NULL, returned_base_quantity TEXT NOT NULL,
                    gross_weight_kg TEXT, container_weight_kg TEXT, net_weight_kg TEXT,
                    package_type_snapshot TEXT NOT NULL DEFAULT '', package_count TEXT NOT NULL DEFAULT '',
                    reason TEXT NOT NULL, notes TEXT NOT NULL DEFAULT '',
                    FOREIGN KEY(return_id) REFERENCES consignment_returns(id) ON DELETE RESTRICT,
                    FOREIGN KEY(consignment_line_id) REFERENCES consignment_lines(id) ON DELETE RESTRICT)""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_consignment_returns_owner_time ON consignment_returns(owner_party_id,occurred_at)")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_consignment_return_lines_source ON consignment_return_lines(consignment_line_id)")
                for table, trigger in (("consignment_returns","trg_consignment_returns"),("consignment_return_lines","trg_consignment_return_lines")):
                    conn.execute("CREATE TRIGGER IF NOT EXISTS {}_no_update BEFORE UPDATE ON {} BEGIN SELECT RAISE(ABORT,'immutable return'); END".format(trigger,table))
                    conn.execute("CREATE TRIGGER IF NOT EXISTS {}_no_delete BEFORE DELETE ON {} BEGIN SELECT RAISE(ABORT,'immutable return'); END".format(trigger,table))
                conn.execute("INSERT INTO schema_migrations(version,applied_at,description) VALUES(3,?,?)", (now_text,"ثبت تغییرناپذیر عودت محموله"))
                conn.execute("PRAGMA user_version=3")
                current = 3
            if current < 4:
                columns = {row[1] for row in conn.execute("PRAGMA table_info(consignment_returns)").fetchall()}
                if "return_time" not in columns:
                    conn.execute("ALTER TABLE consignment_returns ADD COLUMN return_time TEXT NOT NULL DEFAULT ''")
                conn.execute("INSERT INTO schema_migrations(version,applied_at,description) VALUES(4,?,?)",
                             (now_text, "ثبت ساعت محلی عودت در کنار تاریخ سند"))
                conn.execute("PRAGMA user_version=4")
                current = 4
            if current < 5:
                columns = {row[1] for row in conn.execute("PRAGMA table_info(consignment_returns)").fetchall()}
                for column, definition in (
                    ("cancellation_reason", "TEXT NOT NULL DEFAULT ''"),
                    ("cancelled_at", "TEXT"),
                    ("cancelled_by_user_id", "TEXT"),
                ):
                    if column not in columns:
                        conn.execute("ALTER TABLE consignment_returns ADD COLUMN {} {}".format(column, definition))
                conn.execute("DROP TRIGGER IF EXISTS trg_consignment_returns_no_update")
                conn.execute("DROP TRIGGER IF EXISTS trg_consignment_returns_no_delete")
                conn.execute("DROP TRIGGER IF EXISTS trg_consignment_return_lines_no_update")
                conn.execute("DROP TRIGGER IF EXISTS trg_consignment_return_lines_no_delete")
                conn.execute("""CREATE TRIGGER trg_consignment_returns_lifecycle_update
                    BEFORE UPDATE ON consignment_returns
                    WHEN NOT (
                        OLD.status='پیش‌نویس' AND NEW.status='پیش‌نویس'
                        OR OLD.status='پیش‌نویس' AND NEW.status='تأییدشده'
                        OR OLD.status='تأییدشده' AND NEW.status='لغوشده'
                        AND NEW.id=OLD.id AND NEW.document_no=OLD.document_no
                        AND NEW.consignment_id=OLD.consignment_id AND NEW.owner_party_id=OLD.owner_party_id
                        AND NEW.owner_name_snapshot=OLD.owner_name_snapshot AND NEW.jalali_date=OLD.jalali_date
                        AND NEW.gregorian_date=OLD.gregorian_date AND NEW.occurred_at=OLD.occurred_at
                        AND NEW.notes=OLD.notes AND NEW.created_at=OLD.created_at
                        AND NEW.created_by_user_id=OLD.created_by_user_id AND NEW.return_time=OLD.return_time
                    )
                    BEGIN SELECT RAISE(ABORT,'confirmed return documents are immutable except cancellation'); END""")
                conn.execute("""CREATE TRIGGER trg_consignment_returns_draft_delete
                    BEFORE DELETE ON consignment_returns WHEN OLD.status <> 'پیش‌نویس'
                    BEGIN SELECT RAISE(ABORT,'only draft returns can be deleted'); END""")
                conn.execute("""CREATE TRIGGER trg_consignment_return_lines_no_update
                    BEFORE UPDATE ON consignment_return_lines
                    BEGIN SELECT RAISE(ABORT,'return lines are immutable; edit draft by replacing lines'); END""")
                conn.execute("""CREATE TRIGGER trg_consignment_return_lines_draft_delete
                    BEFORE DELETE ON consignment_return_lines
                    WHEN (SELECT status FROM consignment_returns WHERE id=OLD.return_id) <> 'پیش‌نویس'
                    BEGIN SELECT RAISE(ABORT,'only draft return lines can be deleted'); END""")
                conn.execute("INSERT INTO schema_migrations(version,applied_at,description) VALUES(5,?,?)",
                             (now_text, "چرخه پیش‌نویس، ویرایش پیش‌نویس و ابطال قابل‌ردیابی عودت بار"))
                conn.execute("PRAGMA user_version=5")
        self._migrate_waybill_reference_no(now_text)
        self._migrate_vat_amount(now_text)
        self._migrate_return_recovery_state(now_text)

    def _migrate_return_recovery_state(self, now_text):
        """Permit explicit, recoverable return-posting lifecycle states."""
        with self.transaction() as conn:
            columns={row[1] for row in conn.execute("PRAGMA table_info(consignment_returns)").fetchall()}
            if "posting_attempt" not in columns:
                conn.execute("ALTER TABLE consignment_returns ADD COLUMN posting_attempt INTEGER NOT NULL DEFAULT 1")
            conn.execute("DROP TRIGGER IF EXISTS trg_consignment_returns_lifecycle_update")
            conn.execute("""CREATE TRIGGER trg_consignment_returns_lifecycle_update
                BEFORE UPDATE ON consignment_returns
                WHEN NOT (
                    OLD.status='پیش‌نویس' AND NEW.status='پیش‌نویس'
                    OR OLD.status='پیش‌نویس' AND NEW.status='در حال ثبت'
                    OR OLD.status='در حال ثبت' AND NEW.status IN ('تأییدشده','در حال جبران')
                    OR OLD.status='در حال جبران' AND NEW.status IN ('پیش‌نویس','نیازمند رسیدگی')
                    OR OLD.status='تأییدشده' AND NEW.status='در حال ابطال'
                    OR OLD.status='در حال ابطال' AND NEW.status IN ('لغوشده','نیازمند رسیدگی')
                    OR OLD.status='نیازمند رسیدگی' AND NEW.status='پیش‌نویس'
                )
                OR NEW.id<>OLD.id OR NEW.document_no<>OLD.document_no
                OR NEW.consignment_id<>OLD.consignment_id OR NEW.owner_party_id<>OLD.owner_party_id
                OR NEW.owner_name_snapshot<>OLD.owner_name_snapshot OR NEW.created_at<>OLD.created_at
                OR NEW.created_by_user_id<>OLD.created_by_user_id
                BEGIN SELECT RAISE(ABORT,'invalid consignment return lifecycle transition'); END""")
            conn.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at,description) VALUES(8,?,?)",
                         (now_text, "وضعیت‌های قابل بازیابی و شماره تلاش پایدار برای ثبت و ابطال عودت"))
            conn.execute("PRAGMA user_version=8")

    def _migrate_vat_amount(self, now_text):
        """Persist optional VAT on consignment receipts without changing old records."""
        columns = {row[1] for row in self.connection.execute("PRAGMA table_info(consignments)").fetchall()}
        with self.transaction() as conn:
            if "vat_amount_minor" not in columns:
                conn.execute("ALTER TABLE consignments ADD COLUMN vat_amount_minor INTEGER NOT NULL DEFAULT 0")
            conn.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at,description) VALUES(7,?,?)",
                         (now_text, "ثبت مبلغ مستقل مالیات بر ارزش افزوده برای محموله‌های مشمول"))
            conn.execute("PRAGMA user_version=7")

    def _migrate_waybill_reference_no(self, now_text):
        """Add a repeatable external waybill reference without weakening internal IDs.

        document_no remains the unique internal receipt number. The external
        waybill reference may repeat across separate goods receipts and is
        therefore stored independently from the immutable consignment ID.
        """
        columns = {row[1] for row in self.connection.execute("PRAGMA table_info(consignments)").fetchall()}
        if "waybill_reference_no" not in columns:
            with self.transaction() as conn:
                conn.execute("ALTER TABLE consignments ADD COLUMN waybill_reference_no TEXT NOT NULL DEFAULT ''")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_consignments_waybill_reference ON consignments(waybill_reference_no)")
                conn.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at,description) VALUES(6,?,?)",
                             (now_text, "افزودن شماره بارنامه مرجع تکرارپذیر در کنار شماره داخلی یکتای محموله"))
                conn.execute("PRAGMA user_version=6")
        else:
            self.connection.execute("CREATE INDEX IF NOT EXISTS ix_consignments_waybill_reference ON consignments(waybill_reference_no)")
            version = int(self.connection.execute("PRAGMA user_version").fetchone()[0])
            if version < 6:
                with self.transaction() as conn:
                    conn.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at,description) VALUES(6,?,?)",
                                 (now_text, "افزودن شماره بارنامه مرجع تکرارپذیر در کنار شماره داخلی یکتای محموله"))
                    conn.execute("PRAGMA user_version=6")

    def close(self):
        self.connection.close()


class ConsignmentService(object):
    """Validation and lifecycle service for consignment receipts."""

    def __init__(self, database, party_service, catalog_service, numbering_service,
                 inventory_service=None):
        self.database = database
        self.party_service = party_service
        self.catalog_service = catalog_service
        self.numbering_service = numbering_service
        self.inventory_service = inventory_service

    @staticmethod
    def _valid_suffix(value, prefix):
        value = str(value or "").strip()
        if not value.startswith(prefix):
            return False
        suffix = value[len(prefix):]
        return bool(suffix.isdigit() and len(suffix) >= 4)

    def reserve_document_no(self, owner_party_id, on_date=None, actor_user_id="system"):
        """Reserve a unique waybill number, partitioned by owner custom code when present.

        Stored identifiers use ASCII digits (for interoperability with exports and
        scanners); the UI may render them with Persian digits. Legacy parties with
        no custom code retain the old BAR-YYYYMMDD-NNNN numbering convention.
        """
        on_date = on_date or datetime.now().astimezone().date()
        date_key = jalali_date_key(on_date)
        owner = self.party_service.get_party(str(owner_party_id or ""))
        if not owner:
            raise ConsignmentValidationError("صاحب بار برای شماره‌گذاری پیدا نشد.")
        from .persian_text import to_standard_digits
        custom_code = to_standard_digits(str(owner.get("custom_code") or "")).strip()
        if not custom_code:
            ensure_code = getattr(self.party_service, "ensure_custom_code", None)
            if callable(ensure_code):
                custom_code = to_standard_digits(str(ensure_code(
                    str(owner_party_id), actor_user_id=actor_user_id or "system") or "")).strip()
        if not custom_code:
            # Keep the legacy BAR-YYYYMMDD-NNNN format, while synchronizing its
            # counter with the local ledger so restoring the numbering database
            # independently cannot create a duplicate document number.
            legacy_prefix = "BAR-{}-".format(date_key)
            local_max = 0
            for row in self.database.connection.execute(
                    "SELECT document_no FROM consignments WHERE document_no LIKE ?",
                    (legacy_prefix + "%",)).fetchall():
                existing_no = str(row[0] or "")
                if existing_no.startswith(legacy_prefix):
                    suffix = existing_no[len(legacy_prefix):]
                    if suffix.isdigit():
                        local_max = max(local_max, int(suffix))
            numbering_db = getattr(self.numbering_service, "database", None)
            if numbering_db is None:
                raise ConsignmentValidationError("سرویس شماره‌گذاری در دسترس نیست.")
            if hasattr(self.numbering_service, "advance_to_at_least"):
                self.numbering_service.advance_to_at_least(
                    "consignment", on_date=on_date, minimum_value=local_max,
                )
                try:
                    return self.numbering_service.next_number("consignment", on_date=on_date)
                except KeyError as exc:
                    if not exc.args or exc.args[0] != "date_key":
                        raise
            now_text = datetime.now(timezone.utc).isoformat(timespec="seconds")
            with numbering_db.transaction() as numbering_conn:
                seq_row = numbering_conn.execute(
                    "SELECT last_value FROM document_number_sequences WHERE document_type=? AND jalali_date=?",
                    ("consignment", date_key),
                ).fetchone()
                next_value = max(int(seq_row[0]) if seq_row else 0, local_max) + 1
                numbering_conn.execute(
                    """INSERT INTO document_number_sequences(document_type,jalali_date,last_value,updated_at)
                       VALUES(?,?,?,?)
                       ON CONFLICT(document_type,jalali_date) DO UPDATE SET
                       last_value=excluded.last_value, updated_at=excluded.updated_at""",
                    ("consignment", date_key, next_value, now_text),
                )
            return "BAR-{}-{:04d}".format(date_key, next_value)

        if not custom_code.isdigit() or len(custom_code) > 12:
            raise ConsignmentValidationError("کد اختصاصی صاحب بار برای شماره‌گذاری معتبر نیست.")
        prefix = "BAR-{}-{}-".format(date_key, custom_code)
        # The sequence database is shared by all windows. Before allocating, also
        # inspect the operational ledger: it may have been restored independently.
        local_max = 0
        for row in self.database.connection.execute(
                "SELECT document_no FROM consignments WHERE document_no LIKE ?",
                (prefix + "%",)).fetchall():
            existing_no = str(row[0] or "")
            if existing_no.startswith(prefix):
                suffix = existing_no[len(prefix):]
                if suffix.isdigit():
                    local_max = max(local_max, int(suffix))
        numbering_db = getattr(self.numbering_service, "database", None)
        if numbering_db is None:
            raise ConsignmentValidationError("سرویس شماره‌گذاری در دسترس نیست.")
        document_type = "consignment_owner_{}".format(custom_code)
        now_text = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with numbering_db.transaction() as numbering_conn:
            seq_row = numbering_conn.execute(
                "SELECT last_value FROM document_number_sequences WHERE document_type=? AND jalali_date=?",
                (document_type, date_key),
            ).fetchone()
            current_value = int(seq_row[0]) if seq_row else 0
            next_value = max(current_value, local_max) + 1
            numbering_conn.execute(
                """INSERT INTO document_number_sequences(document_type,jalali_date,last_value,updated_at)
                   VALUES(?,?,?,?)
                   ON CONFLICT(document_type,jalali_date) DO UPDATE SET
                   last_value=excluded.last_value, updated_at=excluded.updated_at""",
                (document_type, date_key, next_value, now_text),
            )
        return "{}{:04d}".format(prefix, next_value)

    def _audit(self, conn, consignment_id, actor, event, details=None, now=None):
        conn.execute(
            "INSERT INTO consignment_audit(id,consignment_id,occurred_at,actor_user_id,event_type,details_json) VALUES(?,?,?,?,?,?)",
            (_id(), consignment_id, now or _now(), str(actor or ""), event,
             json.dumps(details or {}, ensure_ascii=False, sort_keys=True)),
        )

    def _normalize_header(self, payload):
        data = dict(payload or {})
        owner_id = str(data.get("owner_party_id") or "")
        owner = self.party_service.get_party(owner_id)
        if not owner or not owner.get("is_active") or "cargo_owner" not in owner.get("roles", ()):
            raise ConsignmentValidationError("صاحب بار معتبر و فعال انتخاب کنید.")
        warehouse_id = str(data.get("warehouse_id") or "")
        warehouse = self.catalog_service.get_warehouse(warehouse_id)
        if not warehouse or not warehouse.get("is_active"):
            raise ConsignmentValidationError("انبار مقصد معتبر و فعال انتخاب کنید.")
        jalali_date, gregorian_date = _jalali_parts(data.get("jalali_date"))
        notes = normalize_persian_display(data.get("notes", "")).strip()
        vat_amount_minor = _amount_integer(data.get("vat_amount_minor", 0), "مالیات بر ارزش افزوده محموله", optional=True)
        return {
            "owner_party_id": owner_id,
            "owner_name_snapshot": owner["display_name"],
            "owner_identity_snapshot": owner.get("national_or_company_id", ""),
            "warehouse_id": warehouse_id,
            "warehouse_name_snapshot": warehouse["name"],
            "waybill_reference_no": normalize_persian_display(data.get("waybill_reference_no", "")).strip()[:100],
            "jalali_date": jalali_date,
            "gregorian_date": gregorian_date,
            "notes": notes,
            "vat_amount_minor": vat_amount_minor,
        }

    def _normalize_line(self, raw, line_no):
        data = dict(raw or {})
        product_id = str(data.get("product_id") or "")
        product = self.catalog_service.get_product(product_id)
        if not product or not product.get("is_active"):
            raise ConsignmentValidationError("ردیف {}: کالای فعال انتخاب کنید.".format(line_no))
        base_unit = self.catalog_service.get_unit(product["base_unit_id"])
        if not base_unit:
            raise ConsignmentValidationError("ردیف {}: واحد پایه کالا پیدا نشد.".format(line_no))
        delivery_unit_id = str(data.get("delivery_unit_id") or product["base_unit_id"])
        if delivery_unit_id == product["base_unit_id"]:
            delivery_unit = base_unit
            conversion_mode = "ثابت"
            factor = Decimal("1")
        else:
            option = next((item for item in product.get("units", ())
                           if item.get("unit_id") == delivery_unit_id and item.get("is_active") and item.get("is_purchase_unit")), None)
            if not option:
                raise ConsignmentValidationError("ردیف {}: واحد تحویل برای ورود این کالا تعریف نشده است.".format(line_no))
            delivery_unit = self.catalog_service.get_unit(delivery_unit_id)
            conversion_mode = option["conversion_mode"]
            factor = Decimal(option["factor_to_base"]) if option.get("factor_to_base") else None
        delivered = _decimal(data.get("delivered_quantity"), "مقدار تحویلی ردیف {}".format(line_no))
        gross = _decimal(data.get("gross_weight_kg"), "وزن ناخالص ردیف {}".format(line_no), allow_zero=True, optional=True)
        tare = _decimal(data.get("container_weight_kg"), "وزن ظرف ردیف {}".format(line_no), allow_zero=True, optional=True)
        if (gross is None) != (tare is None):
            raise ConsignmentValidationError("ردیف {}: برای محاسبه وزن خالص، وزن ناخالص و وزن هر ظرف را هر دو وارد کنید.".format(line_no))
        net = None
        if gross is not None:
            # container_weight_kg is the empty weight of ONE delivery unit
            # (e.g. one sack/carton), not the combined tare for the whole line.
            total_tare = tare * delivered
            if total_tare > gross:
                raise ConsignmentValidationError(
                    "ردیف {}: مجموع وزن ظرف‌ها (وزن هر ظرف × تعداد تحویلی) نمی‌تواند از وزن ناخالص بیشتر باشد.".format(line_no)
                )
            net = gross - total_tare
            if net <= 0:
                raise ConsignmentValidationError("ردیف {}: وزن خالص باید بیشتر از صفر باشد.".format(line_no))
        actual_base = _decimal(data.get("actual_base_quantity"), "مقدار واقعی به واحد پایه", optional=True)
        base_dimension = base_unit["dimension"]
        kg_factor = _base_weight_factor(base_unit) if base_dimension == "وزن" else None
        if base_dimension == "وزن":
            # For known mass units, net measured weight is authoritative and
            # packaging/tare never enters the inventory quantity. For a custom
            # mass unit, require the operator's measured quantity in that exact
            # base unit rather than silently using a generic fixed factor.
            if net is not None and kg_factor is not None:
                base_quantity = net * kg_factor
            elif delivery_unit_id == product["base_unit_id"] and kg_factor is None:
                # When a custom inventory mass unit is selected directly as
                # the delivery unit, delivered_quantity is already expressed
                # in that unit. Do not force a second, confusing base-quantity
                # entry in the receipt UI.
                base_quantity = delivered
            elif actual_base is not None:
                base_quantity = actual_base
            elif net is not None and kg_factor is None:
                raise ConsignmentValidationError(
                    "ردیف {}: واحد پایه وزنی سفارشی است؛ مقدار خالص را به همان واحد پایه وارد کنید.".format(line_no)
                )
            elif conversion_mode == "ثابت":
                base_quantity = delivered * factor
            else:
                raise ConsignmentValidationError(
                    "ردیف {}: مقدار واقعی به واحد پایه را وارد کنید؛ برای واحد وزنی استاندارد می‌توانید وزن ناخالص و ظرف را ثبت کنید.".format(line_no)
                )
        elif conversion_mode == "ثابت":
            base_quantity = delivered * factor
        elif actual_base is not None:
            base_quantity = actual_base
        else:
            raise ConsignmentValidationError(
                "ردیف {}: چون تبدیل واحد متغیر است، مقدار واقعی به واحد پایه را وارد کنید.".format(line_no)
            )
        if base_quantity <= 0:
            raise ConsignmentValidationError("ردیف {}: مقدار نهایی موجودی باید بیشتر از صفر باشد.".format(line_no))
        cargo_mark = normalize_persian_display(data.get("cargo_mark", "")).strip()
        grade = normalize_persian_display(data.get("grade", "")).strip()
        notes = normalize_persian_display(data.get("notes", "")).strip()

        commission_mode = str(data.get("commission_mode") or "بدون قرارداد").strip()
        commission_value = ""
        commission_unit_id = str(data.get("commission_unit_id") or base_unit["id"])
        commission_unit = self.catalog_service.get_unit(commission_unit_id)
        commission_factor = Decimal("1")
        if commission_unit_id != str(base_unit["id"]):
            commission_option = next((item for item in product.get("units", ())
                                      if str(item.get("unit_id")) == commission_unit_id
                                      and item.get("is_active")
                                      and (item.get("is_purchase_unit") or item.get("is_sales_unit"))), None)
            if not commission_option or commission_option.get("conversion_mode") != "ثابت" or not commission_option.get("factor_to_base"):
                raise ConsignmentValidationError("واحد محاسبه حق‌العمل باید واحد فعال با ضریب تبدیل ثابت به واحد پایه کالا باشد.")
            commission_factor = Decimal(str(commission_option["factor_to_base"]))
        if commission_mode not in ("بدون قرارداد", "درصد از فروش خالص", "مبلغ ثابت به‌ازای واحد", "قیمت توافقی صاحب بار"):
            raise ConsignmentValidationError("روش حق‌العمل انتخاب‌شده معتبر نیست.")
        commission_unit_name = ""
        commission_factor_text = ""
        if commission_mode == "بدون قرارداد":
            commission_unit_id = ""
        else:
            if not commission_unit or not commission_unit.get("is_active", 1):
                raise ConsignmentValidationError("واحد محاسبه حق‌العمل معتبر نیست.")
            commission_value_decimal = _decimal(data.get("commission_value"), "نرخ/مبلغ قرارداد حق‌العمل")
            if commission_mode == "درصد از فروش خالص" and commission_value_decimal > Decimal("100"):
                raise ConsignmentValidationError("درصد حق‌العمل نمی‌تواند بیشتر از ۱۰۰ باشد.")
            commission_value = _decimal_text(commission_value_decimal)
            commission_unit_name = commission_unit.get("name", "")
            commission_factor_text = _decimal_text(commission_factor)
        return {
            "id": _id(), "line_no": line_no, "product_id": product_id,
            "product_number": int(product["product_number"]),
            "product_code_snapshot": product.get("product_code", ""),
            "product_name_snapshot": product["name"],
            "cargo_mark": cargo_mark, "grade": grade,
            "delivery_unit_id": delivery_unit_id,
            "delivery_unit_name_snapshot": delivery_unit["name"],
            "delivery_unit_dimension_snapshot": delivery_unit["dimension"],
            "delivered_quantity": _decimal_text(delivered),
            "conversion_mode": conversion_mode,
            "factor_to_base_snapshot": _decimal_text(factor),
            "base_unit_id": base_unit["id"],
            "base_unit_name_snapshot": base_unit["name"],
            "base_unit_dimension_snapshot": base_dimension,
            "base_quantity": _decimal_text(base_quantity),
            "gross_weight_kg": _decimal_text(gross),
            "container_weight_kg": _decimal_text(tare),
            "net_weight_kg": _decimal_text(net),
            "commission_mode": commission_mode,
            "commission_value": commission_value,
            "commission_unit_id": commission_unit_id,
            "commission_unit_name_snapshot": commission_unit_name,
            "commission_factor_to_base_snapshot": commission_factor_text,
            "notes": notes,
        }

    @staticmethod
    def _normalize_transport(raw, leg_code):
        data = dict(raw or {})
        mode = str(data.get("calculation_mode") or "مبلغ ثابت")
        if mode not in ("مبلغ ثابت", "درصد"):
            raise ConsignmentValidationError("روش محاسبه هزینه حمل معتبر نیست.")
        input_value = _decimal(data.get("input_value", 0), "هزینه حمل", allow_zero=True)
        basis = _amount_integer(data.get("calculation_basis", 0), "مبنای محاسبه هزینه")
        if mode == "مبلغ ثابت":
            total = int(input_value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        else:
            if basis <= 0:
                raise ConsignmentValidationError("برای هزینه درصدی مسیر، مبلغ مبنای محاسبه الزامی است.")
            if input_value > Decimal("100"):
                raise ConsignmentValidationError("درصد هزینه حمل نمی‌تواند بیش از ۱۰۰ باشد.")
            total = int((Decimal(basis) * input_value / Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        payer = str(data.get("actual_payer_type") or "فروشگاه")
        bearer = str(data.get("bearer_mode") or payer)
        if payer not in ("فروشگاه", "صاحب بار"):
            raise ConsignmentValidationError("پرداخت‌کننده واقعی هزینه حمل معتبر نیست.")
        if bearer not in ("فروشگاه", "صاحب بار", "مشترک"):
            raise ConsignmentValidationError("مسئول نهایی هزینه حمل معتبر نیست.")
        allocation_mode = str(data.get("allocation_mode") or "درصد")
        if allocation_mode not in ("درصد", "مبلغ ثابت"):
            raise ConsignmentValidationError("روش تقسیم هزینه حمل معتبر نیست.")
        if bearer == "مشترک":
            if allocation_mode == "درصد":
                owner_pct = _decimal(data.get("owner_share_percent", 0), "سهم درصدی صاحب بار", allow_zero=True)
                shop_pct = _decimal(data.get("shop_share_percent", 0), "سهم درصدی فروشگاه", allow_zero=True)
                if owner_pct + shop_pct != Decimal("100"):
                    raise ConsignmentValidationError("در تقسیم درصدی مشترک، مجموع سهم‌ها باید دقیقاً ۱۰۰ درصد باشد.")
                owner_amount = int((Decimal(total) * owner_pct / Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
                shop_amount = total - owner_amount
            else:
                owner_amount = _amount_integer(data.get("owner_share_amount", 0), "سهم مبلغ ثابت صاحب بار")
                shop_amount = _amount_integer(data.get("shop_share_amount", 0), "سهم مبلغ ثابت فروشگاه")
                if owner_amount + shop_amount != total:
                    raise ConsignmentValidationError("مجموع سهم‌های ثابت صاحب بار و فروشگاه باید دقیقاً برابر کل هزینه حمل باشد.")
                if total:
                    owner_pct = Decimal(owner_amount) * Decimal("100") / Decimal(total)
                    shop_pct = Decimal(shop_amount) * Decimal("100") / Decimal(total)
                else:
                    owner_pct, shop_pct = Decimal("0"), Decimal("0")
        elif bearer == "صاحب بار":
            owner_pct, shop_pct = Decimal("100"), Decimal("0")
            owner_amount, shop_amount = total, 0
        else:
            owner_pct, shop_pct = Decimal("0"), Decimal("100")
            owner_amount, shop_amount = 0, total
        return {
            "id": _id(), "leg_code": leg_code, "calculation_mode": mode,
            "input_value": _decimal_text(input_value), "calculation_basis": basis,
            "total_amount": total, "actual_payer_type": payer,
            "bearer_mode": bearer, "allocation_mode": allocation_mode,
            "owner_share_percent": _decimal_text(owner_pct),
            "shop_share_percent": _decimal_text(shop_pct),
            "owner_share_amount": owner_amount, "shop_share_amount": shop_amount,
            "notes": normalize_persian_display(data.get("notes", "")).strip(),
        }

    def _normalize_payload(self, payload):
        data = dict(payload or {})
        header = self._normalize_header(data)
        raw_lines = list(data.get("lines") or ())
        if not raw_lines:
            raise ConsignmentValidationError("محموله باید دست‌کم یک ردیف کالا داشته باشد.")
        lines = [self._normalize_line(item, index) for index, item in enumerate(raw_lines, start=1)]
        raw_costs = data.get("transport_costs") or {}
        costs = [self._normalize_transport(raw_costs.get(code, {}), code) for code in TRANSPORT_LEGS]
        return header, lines, costs

    @guard_payload(ConsignmentValidationError)
    def create_draft(self, payload, actor_user_id, reserved_document_no=None):
        header, lines, costs = self._normalize_payload(payload)
        # A failed local save may leave a harmless sequence gap. The shared
        # allocator and a per-owner sequence prevent duplicate coded waybills.
        on_date = datetime.strptime(header["gregorian_date"], "%Y-%m-%d").date()
        date_key = jalali_date_key(on_date)
        owner = self.party_service.get_party(header["owner_party_id"])
        from .persian_text import to_standard_digits
        custom_code = to_standard_digits(str((owner or {}).get("custom_code") or "")).strip()
        if not custom_code:
            ensure_code = getattr(self.party_service, "ensure_custom_code", None)
            if callable(ensure_code):
                custom_code = to_standard_digits(str(ensure_code(
                    header["owner_party_id"], actor_user_id=actor_user_id) or "")).strip()
        document_no = str(reserved_document_no or "").strip()
        expected_prefix = ("BAR-{}-{}-".format(date_key, custom_code)
                           if custom_code else "BAR-{}-".format(date_key))
        if not self._valid_suffix(document_no, expected_prefix):
            document_no = self.reserve_document_no(header["owner_party_id"], on_date=on_date, actor_user_id=actor_user_id)
        consignment_id, now = _id(), _now()
        with self.database.transaction() as conn:
            conn.execute(
                """INSERT INTO consignments(
                    id,document_no,jalali_date,gregorian_date,owner_party_id,owner_name_snapshot,
                    owner_identity_snapshot,warehouse_id,warehouse_name_snapshot,status,notes,
                    created_at,updated_at,created_by_user_id,updated_by_user_id,waybill_reference_no,vat_amount_minor
                ) VALUES(?,?,?,?,?,?,?,?,?,'پیش‌نویس',?,?,?,?,?,?,?)""",
                (consignment_id, document_no, header["jalali_date"], header["gregorian_date"],
                 header["owner_party_id"], header["owner_name_snapshot"], header["owner_identity_snapshot"],
                 header["warehouse_id"], header["warehouse_name_snapshot"], header["notes"], now, now,
                 str(actor_user_id), str(actor_user_id), header["waybill_reference_no"], header["vat_amount_minor"]),
            )
            self._insert_lines(conn, consignment_id, lines)
            self._insert_costs(conn, consignment_id, costs)
            self._audit(conn, consignment_id, actor_user_id, "create_draft", {"document_no": document_no}, now)
        return self.get(consignment_id)

    def _insert_lines(self, conn, consignment_id, lines):
        for item in lines:
            conn.execute(
                """INSERT INTO consignment_lines(
                    id,consignment_id,line_no,product_id,product_number,product_code_snapshot,product_name_snapshot,
                    cargo_mark,grade,delivery_unit_id,delivery_unit_name_snapshot,delivery_unit_dimension_snapshot,
                    delivered_quantity,conversion_mode,factor_to_base_snapshot,base_unit_id,base_unit_name_snapshot,
                    base_unit_dimension_snapshot,base_quantity,gross_weight_kg,container_weight_kg,net_weight_kg,notes,
                    commission_mode,commission_value,commission_unit_id,commission_unit_name_snapshot,commission_factor_to_base_snapshot
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (item["id"], consignment_id, item["line_no"], item["product_id"], item["product_number"],
                 item["product_code_snapshot"], item["product_name_snapshot"], item["cargo_mark"], item["grade"],
                 item["delivery_unit_id"], item["delivery_unit_name_snapshot"], item["delivery_unit_dimension_snapshot"],
                 item["delivered_quantity"], item["conversion_mode"], item["factor_to_base_snapshot"],
                 item["base_unit_id"], item["base_unit_name_snapshot"], item["base_unit_dimension_snapshot"],
                 item["base_quantity"], item["gross_weight_kg"], item["container_weight_kg"], item["net_weight_kg"], item["notes"],
                 item["commission_mode"], item["commission_value"], item["commission_unit_id"],
                 item["commission_unit_name_snapshot"], item["commission_factor_to_base_snapshot"]),
            )

    @staticmethod
    def _insert_costs(conn, consignment_id, costs):
        for item in costs:
            conn.execute(
                """INSERT INTO consignment_transport_costs(
                    id,consignment_id,leg_code,calculation_mode,input_value,calculation_basis,total_amount,
                    actual_payer_type,bearer_mode,allocation_mode,owner_share_percent,shop_share_percent,
                    owner_share_amount,shop_share_amount,notes
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (item["id"], consignment_id, item["leg_code"], item["calculation_mode"], item["input_value"],
                 item["calculation_basis"], item["total_amount"], item["actual_payer_type"], item["bearer_mode"],
                 item["allocation_mode"], item["owner_share_percent"], item["shop_share_percent"],
                 item["owner_share_amount"], item["shop_share_amount"], item["notes"]),
            )

    def get(self, consignment_id):
        row = self.database.connection.execute("SELECT * FROM consignments WHERE id=?", (str(consignment_id),)).fetchone()
        if not row:
            return None
        item = dict(row)
        item["lines"] = [dict(row) for row in self.database.connection.execute(
            "SELECT * FROM consignment_lines WHERE consignment_id=? ORDER BY line_no", (item["id"],)
        ).fetchall()]
        item["transport_costs"] = [dict(row) for row in self.database.connection.execute(
            "SELECT * FROM consignment_transport_costs WHERE consignment_id=? ORDER BY leg_code", (item["id"],)
        ).fetchall()]
        return item

    def get_dashboard_overview(self, recent_limit=5):
        """Return dashboard counts and a small recent slice without loading all records.

        The regular list() method is intended for interactive lists and may return
        the entire register.  The dashboard needs aggregate counts plus only a
        handful of recent rows, so this query avoids transferring every header and
        then issuing a get() query for each recent document.
        """
        try:
            limit = max(1, min(int(recent_limit), 20))
        except (TypeError, ValueError):
            limit = 5
        counts = self.database.connection.execute(
            """SELECT COUNT(*) AS total_count,
                      SUM(CASE WHEN status='تأییدشده' THEN 1 ELSE 0 END) AS confirmed_count,
                      SUM(CASE WHEN status='پیش‌نویس' THEN 1 ELSE 0 END) AS draft_count,
                      SUM(CASE WHEN status='لغوشده' THEN 1 ELSE 0 END) AS cancelled_count
               FROM consignments"""
        ).fetchone()
        recent = [dict(row) for row in self.database.connection.execute(
            """SELECT * FROM consignments
               ORDER BY gregorian_date DESC,created_at DESC,document_no DESC LIMIT ?""",
            (limit,),
        ).fetchall()]
        if recent:
            ids = [item["id"] for item in recent]
            placeholders = ",".join("?" for _ in ids)
            line_rows = self.database.connection.execute(
                """SELECT * FROM consignment_lines
                   WHERE consignment_id IN ({}) ORDER BY consignment_id,line_no""".format(placeholders),
                ids,
            ).fetchall()
            lines_by_document = {item["id"]: [] for item in recent}
            for line in line_rows:
                lines_by_document.setdefault(line["consignment_id"], []).append(dict(line))
            for item in recent:
                item["lines"] = lines_by_document.get(item["id"], [])
        return {
            "total_count": int((counts["total_count"] if counts else 0) or 0),
            "confirmed_count": int((counts["confirmed_count"] if counts else 0) or 0),
            "draft_count": int((counts["draft_count"] if counts else 0) or 0),
            "cancelled_count": int((counts["cancelled_count"] if counts else 0) or 0),
            "recent": recent,
        }

    def list(self, search="", status="همه", owner_party_id=""):
        clauses, params = [], []
        if status in ("پیش‌نویس", "تأییدشده", "لغوشده"):
            clauses.append("c.status=?")
            params.append(status)
        if owner_party_id:
            clauses.append("c.owner_party_id=?")
            params.append(str(owner_party_id))
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        # The receipt register displays header/audit fields only.  Do not
        # aggregate every row in consignment_lines while opening it: the old
        # derived-table GROUP BY scanned the full detail ledger even though no
        # consumer of list() reads the generated line_count field.  Full item
        # details remain available on demand through get(consignment_id).
        rows = [dict(row) for row in self.database.connection.execute(
            "SELECT c.* FROM consignments AS c" + where
            + " ORDER BY c.gregorian_date DESC,c.created_at DESC,c.document_no DESC", params
        ).fetchall()]
        if str(search or "").strip():
            result = []
            for item in rows:
                lines = self.database.connection.execute(
                    "SELECT product_name_snapshot,product_code_snapshot,cargo_mark FROM consignment_lines WHERE consignment_id=?",
                    (item["id"],),
                ).fetchall()
                values = [item.get("document_no"), item.get("waybill_reference_no"), item.get("jalali_date"),
                          item.get("owner_name_snapshot"), item.get("warehouse_name_snapshot"), item.get("status")]
                for line in lines:
                    values.extend([line["product_name_snapshot"], line["product_code_snapshot"], line["cargo_mark"]])
                if search_matches(search, *values):
                    result.append(item)
            rows = result
        return rows

    def list_owner_performance_documents(self, owner_party_id):
        """Return owner consignment headers and transport costs without loading item lines per document.

        Party performance statements need header snapshots and transport-cost rows,
        not all consignment line/catalog details. Fetching get() once per receipt
        created an N+1 query pattern while selecting a cargo owner.
        """
        owner_id = str(owner_party_id or "").strip()
        if not owner_id:
            return []
        headers = [dict(row) for row in self.database.connection.execute(
            "SELECT * FROM consignments WHERE owner_party_id=? "
            "ORDER BY gregorian_date DESC,created_at DESC,document_no DESC",
            (owner_id,),
        ).fetchall()]
        if not headers:
            return []
        for header in headers:
            header["transport_costs"] = []
        by_id = {str(item.get("id") or ""): item for item in headers if item.get("id")}
        ids = list(by_id)
        for offset in range(0, len(ids), 400):
            batch = ids[offset:offset + 400]
            placeholders = ",".join("?" for _ in batch)
            cost_rows = self.database.connection.execute(
                "SELECT * FROM consignment_transport_costs WHERE consignment_id IN ({}) "
                "ORDER BY consignment_id,leg_code".format(placeholders), batch,
            ).fetchall()
            for raw in cost_rows:
                cost = dict(raw)
                owner_doc = by_id.get(str(cost.get("consignment_id") or ""))
                if owner_doc is not None:
                    owner_doc["transport_costs"].append(cost)
        return headers

    @guard_document('consignments', 'consignment_id', ConsignmentValidationError)
    def update_draft(self, consignment_id, payload, actor_user_id):
        current = self.get(consignment_id)
        if not current:
            raise ConsignmentValidationError("محموله موردنظر پیدا نشد.")
        if current["status"] != "پیش‌نویس":
            raise ConsignmentValidationError("فقط محموله پیش‌نویس قابل ویرایش است.")
        header, lines, costs = self._normalize_payload(payload)
        now = _now()
        document_no = current["document_no"]
        on_date = datetime.strptime(header["gregorian_date"], "%Y-%m-%d").date()
        date_key = jalali_date_key(on_date)
        owner = self.party_service.get_party(header["owner_party_id"])
        from .persian_text import to_standard_digits
        custom_code = to_standard_digits(str((owner or {}).get("custom_code") or "")).strip()
        if not custom_code:
            ensure_code = getattr(self.party_service, "ensure_custom_code", None)
            if callable(ensure_code):
                custom_code = to_standard_digits(str(ensure_code(
                    header["owner_party_id"], actor_user_id=actor_user_id) or "")).strip()
        expected_prefix = ("BAR-{}-{}-".format(date_key, custom_code)
                           if custom_code else "BAR-{}-".format(date_key))
        identity_changed = (header["gregorian_date"] != current["gregorian_date"]
                            or header["owner_party_id"] != current["owner_party_id"])
        if identity_changed or not self._valid_suffix(document_no, expected_prefix):
            document_no = self.reserve_document_no(header["owner_party_id"], on_date=on_date, actor_user_id=actor_user_id)
        # Physical replacement of draft child rows uses a controlled edit path.
        # It is not a deletion of confirmed records; the prior values are retained in audit JSON.
        previous = {
            "header": {
                "document_no": current["document_no"], "jalali_date": current["jalali_date"],
                "owner_party_id": current["owner_party_id"], "owner_name_snapshot": current["owner_name_snapshot"],
                "warehouse_id": current["warehouse_id"], "warehouse_name_snapshot": current["warehouse_name_snapshot"],
                "waybill_reference_no": current.get("waybill_reference_no", ""),
                "vat_amount_minor": current.get("vat_amount_minor", 0),
                "notes": current["notes"],
            },
            "lines": current["lines"], "transport_costs": current["transport_costs"],
        }
        with self.database.transaction() as conn:
            conn.execute(
                "UPDATE consignments SET document_no=?,jalali_date=?,gregorian_date=?,owner_party_id=?,owner_name_snapshot=?,owner_identity_snapshot=?,warehouse_id=?,warehouse_name_snapshot=?,waybill_reference_no=?,vat_amount_minor=?,notes=?,updated_at=?,updated_by_user_id=? WHERE id=? AND status='پیش‌نویس'",
                (document_no, header["jalali_date"], header["gregorian_date"], header["owner_party_id"], header["owner_name_snapshot"],
                 header["owner_identity_snapshot"], header["warehouse_id"], header["warehouse_name_snapshot"],
                 header["waybill_reference_no"], header["vat_amount_minor"], header["notes"], now, str(actor_user_id), str(consignment_id)),
            )
            conn.execute("DELETE FROM consignment_lines WHERE consignment_id=?", (str(consignment_id),))
            conn.execute("DELETE FROM consignment_transport_costs WHERE consignment_id=?", (str(consignment_id),))
            self._insert_lines(conn, str(consignment_id), lines)
            self._insert_costs(conn, str(consignment_id), costs)
            audit_details = dict(previous)
            if document_no != current["document_no"]:
                audit_details["previous_document_no"] = current["document_no"]
                audit_details["new_document_no"] = document_no
            self._audit(conn, str(consignment_id), actor_user_id, "update_draft", audit_details, now)
        return self.get(consignment_id)

    @guard_document('consignments', 'consignment_id', ConsignmentValidationError)
    def revise_confirmed(self, consignment_id, payload, actor_user_id, reason):
        """Edit an untouched confirmed consignment through an audited re-import."""
        reason = normalize_persian_display(reason or "").strip()
        if len(reason) < 5:
            raise ConsignmentValidationError("علت اصلاح محموله قطعی باید حداقل پنج نویسه باشد.")
        current = self.get(consignment_id)
        if not current or current.get("status") != "تأییدشده":
            raise ConsignmentValidationError("فقط محموله تأییدشده از مسیر اصلاح نسخه‌دار قابل ویرایش است.")
        if self.database.connection.execute(
                "SELECT 1 FROM consignment_returns WHERE consignment_id=? LIMIT 1", (str(consignment_id),)).fetchone():
            raise ConsignmentValidationError("برای این محموله عودت ثبت شده است؛ ابتدا باید سند عودت تعیین تکلیف شود.")
        # Validate every replacement row before reversing the existing stock.
        self._normalize_payload(payload)
        revision_id = _id()
        old_snapshot = {
            "header": {key: current.get(key) for key in (
                "document_no", "jalali_date", "gregorian_date", "owner_party_id", "owner_name_snapshot",
                "warehouse_id", "warehouse_name_snapshot", "waybill_reference_no", "notes", "status")},
            "lines": current.get("lines", []), "transport_costs": current.get("transport_costs", []),
            "reason": reason, "revision_id": revision_id,
        }
        if self.inventory_service is not None:
            try:
                self.inventory_service.cancel_consignment_stock(
                    str(consignment_id), str(actor_user_id), "اصلاح محموله: " + reason,
                )
            except Exception as exc:
                raise ConsignmentValidationError(str(exc))
        now = _now()
        with self.database.transaction() as conn:
            row = conn.execute("SELECT status FROM consignments WHERE id=?", (str(consignment_id),)).fetchone()
            if not row or row["status"] != "تأییدشده":
                raise ConsignmentValidationError("وضعیت محموله تغییر کرده است؛ فهرست را تازه‌سازی کنید.")
            self._audit(conn, str(consignment_id), actor_user_id,
                        "ویرایش نسخه قطعی - سابقه پیش از اصلاح", old_snapshot, now)
            conn.execute("UPDATE consignments SET status='پیش‌نویس',updated_at=?,updated_by_user_id=? WHERE id=?",
                         (now, str(actor_user_id), str(consignment_id)))
        updated = self.update_draft(consignment_id, payload, actor_user_id)
        with self.database.transaction() as conn:
            self._audit(conn, str(consignment_id), actor_user_id, "اعمال نسخه جدید محموله",
                        {"revision_id": revision_id, "reason": reason,
                         "previous_document_no": current.get("document_no"),
                         "new_line_count": len(updated.get("lines", []))}, _now())
        # confirm() now owns the immediate, idempotent inventory import for both
        # new receipts and a revised version, so do not duplicate that work here.
        return self.confirm(consignment_id, actor_user_id)

    @guard_document('consignments', 'consignment_id', ConsignmentValidationError)
    def confirm(self, consignment_id, actor_user_id):
        current = self.get(consignment_id)
        if not current:
            raise ConsignmentValidationError("محموله موردنظر پیدا نشد.")
        if current["status"] != "پیش‌نویس":
            raise ConsignmentValidationError("فقط محموله پیش‌نویس قابل تأیید است.")
        now = _now()
        with self.database.transaction() as conn:
            cursor = conn.execute(
                "UPDATE consignments SET status='تأییدشده',confirmed_at=?,confirmed_by_user_id=?,updated_at=?,updated_by_user_id=? WHERE id=? AND status='پیش‌نویس'",
                (now, str(actor_user_id), now, str(actor_user_id), str(consignment_id)),
            )
            if cursor.rowcount != 1:
                raise ConsignmentValidationError("وضعیت محموله تغییر کرده است؛ فهرست را تازه‌سازی کنید.")
            self._audit(conn, str(consignment_id), actor_user_id, "confirm", {"status": "تأییدشده"}, now)
        confirmed = self.get(consignment_id)
        # Inventory posting is an internal bookkeeping step. It must never depend
        # on the optional Bale module or on a cargo owner's digital acknowledgement.
        # import_confirmed_consignments is idempotent (source-line uniqueness), so
        # retries cannot double the stock quantity.
        if self.inventory_service is not None:
            try:
                self.inventory_service.import_confirmed_consignments(self.database, actor_user_id)
            except Exception as exc:
                raise ConsignmentValidationError(
                    "محموله در نرم‌افزار تأیید شد، اما ثبت موجودی انبار کامل نشد؛ "
                    "پس از رفع خطا، همگام‌سازی موجودی را دوباره اجرا کنید. جزئیات: {}".format(exc)
                )
        return confirmed

    @guard_document('consignments', 'consignment_id', ConsignmentValidationError)
    def cancel(self, consignment_id, reason, actor_user_id):
        current = self.get(consignment_id)
        if not current:
            raise ConsignmentValidationError("محموله موردنظر پیدا نشد.")
        if current["status"] != "تأییدشده":
            raise ConsignmentValidationError("فقط محموله تأییدشده از مسیر لغو سند قابل لغو است.")
        reason = normalize_persian_display(reason or "").strip()
        if len(reason) < 5:
            raise ConsignmentValidationError("علت لغو را با حداقل پنج نویسه وارد کنید.")
        # Inventory and consignment data live in separate SQLite databases.
        # The inventory service performs a conservative preflight: an untouched
        # import is reversed through immutable ledger events; any downstream
        # movement blocks ordinary cancellation.
        if self.inventory_service is not None:
            try:
                self.inventory_service.cancel_consignment_stock(
                    str(consignment_id), str(actor_user_id), reason
                )
            except Exception as exc:
                from .inventory import InventoryError
                if isinstance(exc, InventoryError):
                    raise ConsignmentValidationError(str(exc))
                raise
        now = _now()
        with self.database.transaction() as conn:
            cursor = conn.execute(
                "UPDATE consignments SET status='لغوشده',cancelled_at=?,cancelled_by_user_id=?,cancellation_reason=?,updated_at=?,updated_by_user_id=? WHERE id=? AND status='تأییدشده'",
                (now, str(actor_user_id), reason, now, str(actor_user_id), str(consignment_id)),
            )
            if cursor.rowcount != 1:
                raise ConsignmentValidationError("وضعیت محموله تغییر کرده است؛ فهرست را تازه‌سازی کنید.")
            self._audit(conn, str(consignment_id), actor_user_id, "cancel", {"reason": reason}, now)
        return self.get(consignment_id)

    def get_returnable_lines(self, consignment_id):
        doc = self.get(consignment_id)
        if not doc or doc.get("status") != "تأییدشده" or self.inventory_service is None:
            return []
        result=[]
        for line in doc["lines"]:
            src=self.inventory_service.database.connection.execute("SELECT id FROM inventory_sources WHERE source_line_id=?",(line["id"],)).fetchone()
            if not src: continue
            prior=self.database.connection.execute("""SELECT rl.returned_delivery_quantity
                FROM consignment_return_lines rl JOIN consignment_returns r ON r.id=rl.return_id
                WHERE rl.consignment_line_id=? AND r.status='تأییدشده'""",(line["id"],)).fetchall()
            returned=sum((Decimal(r[0]) for r in prior),Decimal("0"))
            ratio=Decimal(line["base_quantity"])/Decimal(line["delivered_quantity"])
            available=sum((Decimal(str(x.get("balance") or "0")) for x in self.inventory_service.get_source_balances(src["id"], "قابل برداشت")), Decimal("0"))
            row=dict(line); row["inventory_source_id"]=src["id"]
            row["available_base_quantity"]=str(available)
            row["remaining_returnable_quantity"]=str(max(Decimal("0"),min(Decimal(line["delivered_quantity"])-returned,available/ratio if ratio else Decimal("0"))))
            result.append(row)
        return result

    def _prepare_return_payload(self, consignment_id, payload):
        doc=self.get(consignment_id)
        if not doc or doc.get("status")!="تأییدشده":
            raise ConsignmentValidationError("عودت فقط از محموله تأییدشده امکان‌پذیر است.")
        by_id={x["id"]:x for x in self.get_returnable_lines(consignment_id)}
        prepared=[]
        seen_line_ids=set()
        for raw in (payload or {}).get("lines",[]):
            line_id=str(raw.get("consignment_line_id") or "")
            if line_id in seen_line_ids:
                raise ConsignmentValidationError(
                    "یک قلم محموله در سند عودت تکرار شده است؛ مقدار آن را در همان ردیف تجمیع کنید."
                )
            seen_line_ids.add(line_id)
            line=by_id.get(line_id)
            if not line: raise ConsignmentValidationError("قلم محموله معتبر نیست.")
            qty=_decimal(raw.get("returned_quantity"),"مقدار عودت")
            if qty>Decimal(line["remaining_returnable_quantity"]):
                raise ConsignmentValidationError("مقدار عودت از موجودی قابل عودت بیشتر است.")
            reason=normalize_persian_display(raw.get("reason") or "").strip()
            if len(reason)<3: raise ConsignmentValidationError("علت عودت برای هر قلم الزامی است.")
            package_count=_decimal(raw.get("package_count") or str(qty),"تعداد بسته")
            returned_total_weight=_decimal(
                raw.get("returned_total_weight_kg"), "وزن کل بار عودت (کیلوگرم)",
                allow_zero=False, optional=True,
            )
            if (returned_total_weight is not None
                    and returned_total_weight.normalize().as_tuple().exponent < -3):
                raise ConsignmentValidationError(
                    "وزن کل بار عودت حداکثر می‌تواند سه رقم اعشار داشته باشد (دقت یک گرم)."
                )
            normalized_line=dict(raw)
            normalized_line["package_count"]=str(package_count)
            normalized_line["returned_total_weight_kg"]=_decimal_text(returned_total_weight) if returned_total_weight is not None else ""
            fraction=qty/Decimal(line["delivered_quantity"])
            base=qty*Decimal(line["base_quantity"])/Decimal(line["delivered_quantity"])
            if returned_total_weight is not None and line.get("base_unit_dimension_snapshot")=="وزن":
                base_unit=self.catalog_service.get_unit(line.get("base_unit_id")) if self.catalog_service is not None else None
                kg_to_base=_base_weight_factor(base_unit) if base_unit else None
                if kg_to_base is None and base_unit and base_unit.get("weight_to_kg_factor"):
                    kg_to_base=Decimal("1")/Decimal(to_standard_decimal_text(base_unit["weight_to_kg_factor"]))
                if kg_to_base is None:
                    raise ConsignmentValidationError(
                        "برای محاسبه مقدار موجودی، واحد پایه وزنی این کالا باید ضریب تبدیل معتبر به کیلوگرم داشته باشد."
                    )
                base=returned_total_weight*kg_to_base
            if base > Decimal(str(line.get("available_base_quantity") or "0")):
                raise ConsignmentValidationError("وزن/مقدار واردشده برای عودت از موجودی قابل برداشت بیشتر است.")
            prepared.append((line,qty,base,reason,fraction,normalized_line))
        if not prepared: raise ConsignmentValidationError("حداقل یک قلم برای عودت وارد کنید.")
        jdate,gdate=_jalali_parts((payload or {}).get("jalali_date"))
        return_time=to_standard_digits(str((payload or {}).get("return_time") or datetime.now().strftime("%H:%M"))).strip()
        try: datetime.strptime(return_time,"%H:%M")
        except ValueError: raise ConsignmentValidationError("ساعت عودت را به‌شکل ساعت:دقیقه وارد کنید.")
        return doc,prepared,jdate,gdate,return_time

    def _insert_return_lines(self, conn, return_id, prepared):
        for line,qty,base,reason,fraction,raw in prepared:
            gross=Decimal(line["gross_weight_kg"])*fraction if line.get("gross_weight_kg") else None
            tare=Decimal(line["container_weight_kg"])*qty if line.get("container_weight_kg") else None
            net=Decimal(line["net_weight_kg"])*fraction if line.get("net_weight_kg") else None
            manual_net=raw.get("returned_total_weight_kg")
            if manual_net:
                net=Decimal(manual_net)
                if tare is not None:
                    gross=net+tare
            conn.execute("""INSERT INTO consignment_return_lines VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (_id(),return_id,line["id"],line["product_name_snapshot"],line.get("cargo_mark",""),
                 line["delivery_unit_name_snapshot"],_decimal_text(qty),line["base_unit_name_snapshot"],_decimal_text(base),
                 str(gross or ""),str(tare or ""),str(net or ""),
                 normalize_persian_display(raw.get("package_type") or line["delivery_unit_name_snapshot"]),
                 normalize_persian_display(raw.get("package_count") or str(qty)),reason,
                 normalize_persian_display(raw.get("notes") or "")))

    def _post_return_inventory(self, return_id, return_no, lines, actor_user_id, posting_attempt=1):
        # A retry within one attempt reuses the same key. A fully compensated
        # attempt advances the persisted counter before reversal, so a later
        # user retry receives a fresh key without risking duplicate postings.
        for line in lines:
            source = self.inventory_service.database.connection.execute(
                "SELECT id FROM inventory_sources WHERE source_line_id=?", (line["consignment_line_id"],)
            ).fetchone()
            if not source:
                raise ConsignmentValidationError("منبع موجودی یکی از ردیف‌های عودت پیدا نشد.")
            self.inventory_service.return_consignment_quantity(
                source["id"], Decimal(line["returned_base_quantity"]), return_no,
                actor_user_id, line["reason"],
                "consignment-return:{}:{}:{}".format(return_id,posting_attempt,line["consignment_line_id"]), _now())

    def _set_return_status(self, return_id, expected_status, new_status, actor_user_id,
                           event_type, details=None, extra_updates=None):
        now=_now()
        assignments=["status=?"]
        values=[new_status]
        for column,value in (extra_updates or {}).items():
            assignments.append("{}=?".format(column))
            values.append(value)
        values.extend([str(return_id), expected_status])
        with self.database.transaction() as conn:
            changed=conn.execute(
                "UPDATE consignment_returns SET {} WHERE id=? AND status=?".format(",".join(assignments)),
                tuple(values),
            )
            if changed.rowcount!=1:
                raise ConsignmentValidationError("وضعیت سند عودت تغییر کرده است؛ فهرست را تازه‌سازی کنید.")
            current=conn.execute("SELECT consignment_id,document_no FROM consignment_returns WHERE id=?",
                                 (str(return_id),)).fetchone()
            self._audit(conn,current["consignment_id"],actor_user_id,event_type,
                        dict(details or {}, return_id=str(return_id), return_no=current["document_no"],
                             from_status=expected_status, to_status=new_status),now)

    def _mark_return_needs_review(self, return_id, actor_user_id, error_text):
        current=self.get_return(return_id)
        if not current:
            return
        if current.get("status")=="نیازمند رسیدگی":
            return
        self._set_return_status(
            return_id,current["status"],"نیازمند رسیدگی",actor_user_id,"return_recovery_required",
            {"error":str(error_text)},
            {"cancellation_reason":"جبران خودکار گردش موجودی ناموفق بود: {}".format(str(error_text)[:900])},
        )

    def create_return(self, consignment_id, payload, actor_user_id, confirm=True):
        doc,prepared,jdate,gdate,return_time=self._prepare_return_payload(consignment_id,payload)
        now=_now(); rid=_id()
        number=self.numbering_service.next_number("consignment_return",on_date=datetime.strptime(gdate,"%Y-%m-%d").date())
        status="در حال ثبت" if confirm else "پیش‌نویس"
        with self.database.transaction() as conn:
            conn.execute("""INSERT INTO consignment_returns(
                id,document_no,consignment_id,owner_party_id,owner_name_snapshot,jalali_date,
                gregorian_date,occurred_at,status,notes,created_at,created_by_user_id,return_time
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (rid,number,consignment_id,doc["owner_party_id"],doc["owner_name_snapshot"],jdate,gdate,now,
                 status,normalize_persian_display((payload or {}).get("notes") or ""),now,str(actor_user_id),return_time))
            self._insert_return_lines(conn,rid,prepared)
            self._audit(conn,consignment_id,actor_user_id,"return_posting_started" if confirm else "return_draft",
                {"return_no":number,"return_id":rid,"status":status,
                 "lines":[{"product":x[0]["product_name_snapshot"],"quantity":str(x[1]),
                           "unit":x[0]["delivery_unit_name_snapshot"],"total_weight_kg":x[5].get("returned_total_weight_kg") or "",
                           "reason":x[3]} for x in prepared]},now)
        if confirm:
            try:
                return self._resume_return_confirmation(rid,actor_user_id)
            except Exception as exc:
                latest=self.get_return(rid) or {}
                wrapped=ConsignmentValidationError(
                    "ثبت قطعی عودت شماره {} کامل نشد. وضعیت فعلی سند: {}. {}".format(
                        number,latest.get("status","نامشخص"),exc))
                wrapped.return_id=rid
                raise wrapped
        return self.get_return(rid)

    def update_return_draft(self, return_id, payload, actor_user_id):
        current=self.get_return(return_id)
        if not current or current.get("status")!="پیش‌نویس":
            raise ConsignmentValidationError("فقط عودت پیش‌نویس قابل ویرایش است.")
        doc,prepared,jdate,gdate,return_time=self._prepare_return_payload(current["consignment_id"],payload)
        with self.database.transaction() as conn:
            conn.execute("UPDATE consignment_returns SET jalali_date=?,gregorian_date=?,occurred_at=?,notes=?,return_time=? WHERE id=? AND status='پیش‌نویس'",
                         (jdate,gdate,_now(),normalize_persian_display((payload or {}).get("notes") or ""),return_time,str(return_id)))
            conn.execute("DELETE FROM consignment_return_lines WHERE return_id=?",(str(return_id),))
            self._insert_return_lines(conn,str(return_id),prepared)
            self._audit(conn,current["consignment_id"],actor_user_id,"return_draft_edit",
                {"return_no":current["document_no"],"return_id":str(return_id)},_now())
        return self.get_return(return_id)

    def confirm_return(self, return_id, actor_user_id):
        current=self.get_return(return_id)
        if not current or current.get("status")!="پیش‌نویس":
            raise ConsignmentValidationError("فقط عودت پیش‌نویس قابل قطعی‌سازی است.")
        # Recheck each row against live, remaining stock immediately before posting.
        available={row["id"]:row for row in self.get_returnable_lines(current["consignment_id"])}
        for line in current["lines"]:
            source=available.get(line["consignment_line_id"])
            if (not source
                    or Decimal(line["returned_delivery_quantity"])>Decimal(source["remaining_returnable_quantity"])
                    or Decimal(line["returned_base_quantity"])>Decimal(source.get("available_base_quantity") or "0")):
                raise ConsignmentValidationError("موجودی قابل عودت تغییر کرده است؛ پیش‌نویس را ویرایش کنید.")
        self._set_return_status(return_id,"پیش‌نویس","در حال ثبت",actor_user_id,"return_posting_started")
        return self._resume_return_confirmation(return_id,actor_user_id)

    def _resume_return_confirmation(self, return_id, actor_user_id):
        current=self.get_return(return_id)
        if not current or current.get("status")!="در حال ثبت":
            raise ConsignmentValidationError("سند در وضعیت قابل ادامهٔ ثبت موجودی نیست.")
        try:
            self._post_return_inventory(return_id,current["document_no"],current["lines"],actor_user_id,
                                        current.get("posting_attempt",1))
        except Exception as posting_error:
            # Persist the next attempt number and a dedicated compensation
            # state BEFORE touching the inventory database. A crash at any
            # point can then safely resume the reversal without re-posting.
            # This state is persisted before compensation so recovery can resume
            # safely even if the process stops between individual reversals.
            try:
                self._set_return_status(
                    return_id,"در حال ثبت","در حال جبران",actor_user_id,
                    "return_posting_failed_compensation_started",
                    {"posting_error":str(posting_error)},
                    {"posting_attempt":int(current.get("posting_attempt") or 1)+1,
                     "cancellation_reason":"جبران گردش ناقص عودت: {}".format(str(posting_error)[:900])},
                )
            except Exception as state_error:
                raise ConsignmentValidationError(
                    "ثبت موجودی ناموفق بود و وضعیت جبران در پایگاه محموله ثبت نشد. سند در «در حال ثبت» باقی ماند؛ "
                    "مدیر باید بازیابی را اجرا کند. خطا: {}".format(state_error))
            try:
                self.inventory_service.reverse_consignment_return(
                    current["document_no"],actor_user_id,"جبران خودکار ثبت ناقص عودت",require_match=False)
            except Exception as compensation_error:
                try:
                    self._mark_return_needs_review(return_id,actor_user_id,
                        "ثبت: {} | جبران: {}".format(posting_error,compensation_error))
                except Exception:
                    pass
                raise ConsignmentRecoveryRequired(posting_error,compensation_error)
            try:
                self._set_return_status(return_id,"در حال جبران","پیش‌نویس",actor_user_id,
                                        "return_compensation_completed",extra_updates={"cancellation_reason":""})
            except Exception as state_error:
                raise ConsignmentRecoveryRequired(posting_error,state_error)
            raise posting_error
        # If this database transition fails after inventory commits, keep the
        # document in 'در حال ثبت'. A retry uses the same inventory idempotency
        # keys and can finish the status transition without duplicating stock.
        try:
            self._set_return_status(return_id,"در حال ثبت","تأییدشده",actor_user_id,"return_confirm")
        except Exception as exc:
            latest=self.get_return(return_id) or {}
            if latest.get("status")=="تأییدشده":
                return latest
            raise ConsignmentValidationError(
                "گردش موجودی ثبت شده، اما نهایی‌سازی سند کامل نشد. سند در وضعیت «در حال ثبت» باقی ماند؛ "
                "از گزینه بازیابی سند برای تکمیل امن عملیات استفاده کنید. جزئیات: {}".format(exc))
        return self.get_return(return_id)

    def delete_return_draft(self, return_id, actor_user_id, reason=""):
        current=self.get_return(return_id)
        if not current or current.get("status")!="پیش‌نویس":
            raise ConsignmentValidationError("فقط عودت پیش‌نویس قابل حذف است؛ عودت قطعی باید ابطال شود.")
        with self.database.transaction() as conn:
            conn.execute("DELETE FROM consignment_return_lines WHERE return_id=?",(str(return_id),))
            conn.execute("DELETE FROM consignment_returns WHERE id=? AND status='پیش‌نویس'",(str(return_id),))
            self._audit(conn,current["consignment_id"],actor_user_id,"return_draft_delete",
                {"return_no":current["document_no"],"reason":normalize_persian_display(reason or "")},_now())
        return True

    def cancel_return(self, return_id, actor_user_id, reason):
        current=self.get_return(return_id)
        reason=normalize_persian_display(reason or "").strip()
        if not current:
            raise ConsignmentValidationError("سند عودت پیدا نشد.")
        if current.get("status")=="تأییدشده":
            if len(reason)<3:
                raise ConsignmentValidationError("علت ابطال عودت را وارد کنید.")
            self._set_return_status(
                return_id,"تأییدشده","در حال ابطال",actor_user_id,"return_cancellation_started",
                {"reason":reason},{"cancellation_reason":reason},
            )
            current=self.get_return(return_id)
        elif current.get("status")=="در حال ابطال":
            reason=reason or current.get("cancellation_reason","")
        else:
            raise ConsignmentValidationError("فقط عودت قطعی و فعال قابل ابطال است.")
        return self._resume_return_cancellation(current,actor_user_id,reason)

    def _resume_return_cancellation(self, current, actor_user_id, reason):
        return_id=current["id"]
        try:
            self.inventory_service.reverse_consignment_return(
                current["document_no"],actor_user_id,reason or "تکمیل ابطال عودت",
                "cancel:{}".format(return_id),require_match=True)
        except Exception as exc:
            raise ConsignmentValidationError(
                "عملیات ابطال هنوز کامل نشده است؛ سند در وضعیت «در حال ابطال» باقی ماند تا مدیر بتواند آن را بازیابی کند: {}".format(exc))
        now=_now()
        self._set_return_status(
            return_id,"در حال ابطال","لغوشده",actor_user_id,"return_cancel",
            {"reason":reason or current.get("cancellation_reason","")},
            {"cancellation_reason":reason or current.get("cancellation_reason", ""),
             "cancelled_at":now,"cancelled_by_user_id":str(actor_user_id)},
        )
        return self.get_return(return_id)

    def recover_return(self, return_id, actor_user_id):
        """Safely resume or compensate an interrupted cross-database return."""
        current=self.get_return(return_id)
        if not current:
            raise ConsignmentValidationError("سند عودت پیدا نشد.")
        status=current.get("status")
        if status=="در حال ثبت":
            return self._resume_return_confirmation(return_id,actor_user_id)
        if status=="در حال ابطال":
            return self._resume_return_cancellation(
                current,actor_user_id,current.get("cancellation_reason", "تکمیل ابطال عودت"))
        if status in ("در حال جبران","نیازمند رسیدگی"):
            try:
                self.inventory_service.reverse_consignment_return(
                    current["document_no"],actor_user_id,
                    "جبران دستی گردش ناقص عودت توسط مدیر",require_match=False)
            except Exception as exc:
                raise ConsignmentValidationError(
                    "جبران گردش موجودی هنوز کامل نشده است؛ وضعیت سند تغییر نکرد: {}".format(exc))
            self._set_return_status(
                return_id,status,"پیش‌نویس",actor_user_id,"return_recovered_to_draft",
                {"recovery":"partial inventory postings were reversed"},
                {"cancellation_reason":""},
            )
            return self.get_return(return_id)
        raise ConsignmentValidationError("این سند در وضعیت نیازمند بازیابی نیست.")

    def get_return(self, return_id):
        row=self.database.connection.execute("SELECT * FROM consignment_returns WHERE id=?",(str(return_id),)).fetchone()
        if not row:return None
        item=dict(row)
        source_doc=self.database.connection.execute("SELECT document_no FROM consignments WHERE id=?",(item["consignment_id"],)).fetchone()
        item["consignment_document_no"] = source_doc["document_no"] if source_doc else ""
        item["lines"]=[dict(x) for x in self.database.connection.execute("SELECT * FROM consignment_return_lines WHERE return_id=? ORDER BY rowid",(str(return_id),)).fetchall()]
        return item

    def list_returns(self, owner_party_id="", consignment_id=""):
        sql="SELECT * FROM consignment_returns WHERE 1=1"; args=[]
        if owner_party_id:sql+=" AND owner_party_id=?";args.append(str(owner_party_id))
        if consignment_id:sql+=" AND consignment_id=?";args.append(str(consignment_id))
        sql+=" ORDER BY occurred_at DESC,document_no DESC"; out=[]
        for row in self.database.connection.execute(sql,args).fetchall():
            item=dict(row)
            source_doc=self.database.connection.execute("SELECT document_no FROM consignments WHERE id=?",(item["consignment_id"],)).fetchone()
            item["consignment_document_no"] = source_doc["document_no"] if source_doc else ""
            item["lines"]=[dict(x) for x in self.database.connection.execute("SELECT * FROM consignment_return_lines WHERE return_id=? ORDER BY rowid",(item["id"],)).fetchall()];out.append(item)
        return out

    def audit_for(self, consignment_id):
        rows = self.database.connection.execute(
            "SELECT occurred_at,actor_user_id,event_type,details_json FROM consignment_audit WHERE consignment_id=? ORDER BY occurred_at DESC,id DESC",
            (str(consignment_id),),
        ).fetchall()
        return [dict(row, details=json.loads(row["details_json"])) for row in rows]
