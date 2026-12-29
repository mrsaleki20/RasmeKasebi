"""Double-entry accounting foundation for Rasme Kasebi (Stage 12.2.1).

The ledger is deliberately stored in its own SQLite database. Operational
modules keep their own source documents; journal entries point back to those
immutable source identifiers and use idempotency keys to prevent duplicate
posting when later stages connect their outboxes to this ledger.
"""
import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone, date, timedelta
from decimal import Decimal, ROUND_HALF_UP

from .diagnostics import diagnostic_timed

CURRENCIES = ("IRR", "IRT")
ACCOUNT_TYPES = ("asset", "liability", "equity", "revenue", "expense")
NORMAL_SIDES = ("debit", "credit")
SCHEMA_VERSION = 12

# Internal sentinel distinguishes "no cached state supplied" from a cached absence.
# It allows batch synchronizers to load owner-sync rows once instead of issuing one
# SELECT per historical commission/freight row on every dashboard refresh.
_OWNER_SYNC_UNLOADED = object()


def _validated_accounting_dates(jalali_text, gregorian_text):
    """Reject invalid or mismatched Jalali/Gregorian transaction dates."""
    from rasme_kasebi_persian.core.jalali import jalali_to_gregorian
    raw_jalali = str(jalali_text or "").strip()
    raw_gregorian = str(gregorian_text or "").strip()
    trans = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
    raw_jalali = raw_jalali.translate(trans).replace("-", "/").replace(".", "/")
    try:
        parts = raw_jalali.split("/")
        if len(parts) != 3 or not all(part.isdigit() for part in parts):
            raise ValueError
        converted = jalali_to_gregorian(*(int(part) for part in parts))
        gregorian = date.fromisoformat(raw_gregorian)
    except (ValueError, TypeError):
        raise AccountingValidationError("تاریخ شمسی یا میلادی معتبر نیست.")
    if converted != gregorian:
        raise AccountingValidationError("تاریخ شمسی و میلادی با یکدیگر مطابقت ندارند.")
    return gregorian


def _now_text():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _new_id():
    return str(uuid.uuid4())


def _unwrap_internal_sync_service(service):
    """Return a core service for trusted cross-database synchronization.

    The desktop UI exposes ``ModuleGatedServiceProxy`` instances whose public
    API intentionally hides ``database``. Cross-ledger reconciliation needs
    to read immutable source snapshots from each service's own database, so a
    proxy passed from the UI would fail with ``AttributeError('database')``.
    Only the accounting synchronizer calls this helper, after the caller has
    already entered an authorized accounting workflow.
    """
    current = service
    # A wrapper may have been layered more than once in a development profile.
    # Access its private target explicitly: normal service consumers must keep
    # going through the gating proxy.
    for _ in range(8):
        if current is None or current.__class__.__name__ != "ModuleGatedServiceProxy":
            break
        try:
            current = object.__getattribute__(current, "_service")
        except (AttributeError, TypeError):
            break
    return current


def _json(value):
    return json.dumps(value or {}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def calculate_party_running_balances(rows, opening_balance_minor=0):
    """Apply every posted party-ledger line exactly once, in chronological order.

    The result is debit-positive across customer, supplier and cargo-owner
    control accounts: positive means the party owes the shop; negative means
    the shop owes the party.  Rendering order is a UI concern and must never
    change these historical balances.
    """
    running = int(opening_balance_minor or 0)
    result = []
    for raw in rows or ():
        item = dict(raw or {})
        debit = int(item.get("debit_minor") or 0)
        credit = int(item.get("credit_minor") or 0)
        delta = debit - credit
        before = running
        running += delta
        item["balance_before_minor"] = before
        item["balance_delta_minor"] = delta
        item["running_net_debit_minor"] = running
        item["balance_after_minor"] = running
        result.append(item)
    return result, running


class AccountingValidationError(ValueError):
    """Invalid account, journal, or ledger operation."""


class AccountingDatabase(object):
    """Versioned SQLite storage for the chart of accounts and general ledger."""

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
        now_text = now_text or _now_text()
        with self.transaction() as conn:
            current = int(conn.execute("PRAGMA user_version").fetchone()[0])
            if current > SCHEMA_VERSION:
                raise RuntimeError("ساختار دفترکل از نسخه برنامه جدیدتر است.")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS accounting_schema_migrations("
                "version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL, description TEXT NOT NULL)"
            )
            if current < 1:
                conn.execute("""CREATE TABLE chart_of_accounts(
                    id TEXT PRIMARY KEY,
                    account_code TEXT NOT NULL UNIQUE,
                    account_name TEXT NOT NULL,
                    account_type TEXT NOT NULL CHECK(account_type IN ('asset','liability','equity','revenue','expense')),
                    normal_side TEXT NOT NULL CHECK(normal_side IN ('debit','credit')),
                    parent_account_id TEXT,
                    is_system INTEGER NOT NULL DEFAULT 0 CHECK(is_system IN (0,1)),
                    is_postable INTEGER NOT NULL DEFAULT 1 CHECK(is_postable IN (0,1)),
                    is_active INTEGER NOT NULL DEFAULT 1 CHECK(is_active IN (0,1)),
                    required_party_role TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    created_by_user_id TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    updated_by_user_id TEXT NOT NULL,
                    FOREIGN KEY(parent_account_id) REFERENCES chart_of_accounts(id) ON DELETE RESTRICT,
                    CHECK(required_party_role IN ('','customer','supplier','cargo_owner'))
                )""")
                conn.execute("CREATE INDEX ix_chart_accounts_parent ON chart_of_accounts(parent_account_id,account_code)")
                conn.execute("CREATE INDEX ix_chart_accounts_type ON chart_of_accounts(account_type,is_active,account_code)")
                conn.execute("""CREATE TABLE accounting_sequences(
                    sequence_key TEXT PRIMARY KEY,
                    next_number INTEGER NOT NULL CHECK(next_number >= 1)
                )""")
                conn.execute("INSERT INTO accounting_sequences(sequence_key,next_number) VALUES('journal',1)")
                conn.execute("""CREATE TABLE accounting_journals(
                    id TEXT PRIMARY KEY,
                    journal_no TEXT NOT NULL UNIQUE,
                    jalali_date TEXT NOT NULL,
                    gregorian_date TEXT NOT NULL,
                    description TEXT NOT NULL,
                    source_module TEXT NOT NULL DEFAULT 'manual',
                    source_type TEXT NOT NULL DEFAULT 'manual',
                    source_id TEXT NOT NULL DEFAULT '',
                    source_document_no_snapshot TEXT NOT NULL DEFAULT '',
                    currency_code TEXT NOT NULL CHECK(currency_code IN ('IRR','IRT')),
                    status TEXT NOT NULL CHECK(status IN ('draft','posted')),
                    idempotency_key TEXT UNIQUE,
                    reversal_of_journal_id TEXT UNIQUE,
                    created_at TEXT NOT NULL,
                    created_by_user_id TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    updated_by_user_id TEXT NOT NULL,
                    posted_at TEXT,
                    posted_by_user_id TEXT,
                    FOREIGN KEY(reversal_of_journal_id) REFERENCES accounting_journals(id) ON DELETE RESTRICT
                )""")
                conn.execute("CREATE INDEX ix_accounting_journal_date ON accounting_journals(gregorian_date,created_at,journal_no)")
                conn.execute("CREATE INDEX ix_accounting_journal_source ON accounting_journals(source_module,source_type,source_id)")
                conn.execute("CREATE INDEX ix_accounting_journal_status ON accounting_journals(status,created_at)")
                conn.execute("""CREATE TABLE accounting_journal_lines(
                    id TEXT PRIMARY KEY,
                    journal_id TEXT NOT NULL,
                    line_no INTEGER NOT NULL,
                    account_id TEXT NOT NULL,
                    account_code_snapshot TEXT NOT NULL DEFAULT '',
                    account_name_snapshot TEXT NOT NULL DEFAULT '',
                    party_id TEXT NOT NULL DEFAULT '',
                    party_name_snapshot TEXT NOT NULL DEFAULT '',
                    description TEXT NOT NULL DEFAULT '',
                    debit_minor INTEGER NOT NULL DEFAULT 0 CHECK(debit_minor >= 0),
                    credit_minor INTEGER NOT NULL DEFAULT 0 CHECK(credit_minor >= 0),
                    source_line_id TEXT NOT NULL DEFAULT '',
                    consignment_id TEXT NOT NULL DEFAULT '',
                    cargo_mark_snapshot TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(journal_id) REFERENCES accounting_journals(id) ON DELETE RESTRICT,
                    FOREIGN KEY(account_id) REFERENCES chart_of_accounts(id) ON DELETE RESTRICT,
                    UNIQUE(journal_id,line_no),
                    CHECK(typeof(debit_minor)='integer' AND typeof(credit_minor)='integer'),
                    CHECK((debit_minor > 0 AND credit_minor = 0) OR (credit_minor > 0 AND debit_minor = 0))
                )""")
                conn.execute("CREATE INDEX ix_accounting_lines_account ON accounting_journal_lines(account_id,journal_id)")
                conn.execute("CREATE INDEX ix_accounting_lines_party ON accounting_journal_lines(party_id,journal_id)")
                conn.execute("CREATE INDEX ix_accounting_lines_source ON accounting_journal_lines(source_line_id)")
                conn.execute("""CREATE TABLE financial_account_ledger_links(
                    financial_account_id TEXT PRIMARY KEY,
                    financial_account_kind TEXT NOT NULL CHECK(financial_account_kind IN ('cashbox','bank')),
                    financial_account_title_snapshot TEXT NOT NULL,
                    ledger_account_id TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL,
                    created_by_user_id TEXT NOT NULL,
                    FOREIGN KEY(ledger_account_id) REFERENCES chart_of_accounts(id) ON DELETE RESTRICT
                )""")
                conn.execute("""CREATE TABLE accounting_audit(
                    id TEXT PRIMARY KEY,
                    journal_id TEXT NOT NULL DEFAULT '',
                    account_id TEXT NOT NULL DEFAULT '',
                    occurred_at TEXT NOT NULL,
                    actor_user_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    details_json TEXT NOT NULL DEFAULT '{}'
                )""")
                conn.execute("CREATE INDEX ix_accounting_audit_journal ON accounting_audit(journal_id,occurred_at)")
                conn.execute("""CREATE TRIGGER trg_accounting_journal_insert_draft
                    BEFORE INSERT ON accounting_journals WHEN NEW.status <> 'draft'
                    BEGIN SELECT RAISE(ABORT,'accounting journals must start as drafts'); END""")
                conn.execute("""CREATE TRIGGER trg_accounting_journal_post_validation
                    BEFORE UPDATE OF status ON accounting_journals
                    WHEN OLD.status='draft' AND NEW.status='posted'
                    BEGIN
                        SELECT CASE WHEN (SELECT COUNT(*) FROM accounting_journal_lines WHERE journal_id=OLD.id) < 2
                            THEN RAISE(ABORT,'accounting journal needs at least two lines') END;
                        SELECT CASE WHEN
                            (SELECT COALESCE(SUM(debit_minor),0) FROM accounting_journal_lines WHERE journal_id=OLD.id) <= 0
                            OR (SELECT COALESCE(SUM(debit_minor),0) FROM accounting_journal_lines WHERE journal_id=OLD.id)
                             <> (SELECT COALESCE(SUM(credit_minor),0) FROM accounting_journal_lines WHERE journal_id=OLD.id)
                            THEN RAISE(ABORT,'accounting journal is not balanced') END;
                        SELECT CASE WHEN EXISTS(
                            SELECT 1 FROM accounting_journal_lines l JOIN chart_of_accounts a ON a.id=l.account_id
                            WHERE l.journal_id=OLD.id AND (a.is_postable<>1 OR
                                (a.is_active<>1 AND (SELECT source_type FROM accounting_journals WHERE id=OLD.id)<>'reversal'))
                        ) THEN RAISE(ABORT,'accounting journal contains inactive or non-postable accounts') END;
                        SELECT CASE WHEN EXISTS(
                            SELECT 1 FROM accounting_journal_lines l JOIN chart_of_accounts a ON a.id=l.account_id
                            WHERE l.journal_id=OLD.id AND a.required_party_role<>'' AND l.party_id=''
                        ) THEN RAISE(ABORT,'accounting journal is missing a required party') END;
                    END""")
                conn.execute("""CREATE TRIGGER trg_accounting_posted_journal_no_update
                    BEFORE UPDATE ON accounting_journals WHEN OLD.status='posted'
                    BEGIN SELECT RAISE(ABORT,'posted accounting journals are immutable'); END""")
                conn.execute("""CREATE TRIGGER trg_accounting_posted_journal_no_delete
                    BEFORE DELETE ON accounting_journals WHEN OLD.status='posted'
                    BEGIN SELECT RAISE(ABORT,'posted accounting journals cannot be deleted'); END""")
                conn.execute("""CREATE TRIGGER trg_accounting_posted_line_no_insert
                    BEFORE INSERT ON accounting_journal_lines
                    WHEN (SELECT status FROM accounting_journals WHERE id=NEW.journal_id) <> 'draft'
                    BEGIN SELECT RAISE(ABORT,'lines can be added only to draft journals'); END""")
                conn.execute("""CREATE TRIGGER trg_accounting_posted_line_no_update
                    BEFORE UPDATE ON accounting_journal_lines
                    WHEN (SELECT status FROM accounting_journals WHERE id=OLD.journal_id) <> 'draft'
                    BEGIN SELECT RAISE(ABORT,'posted accounting lines are immutable'); END""")
                conn.execute("""CREATE TRIGGER trg_accounting_posted_line_no_delete
                    BEFORE DELETE ON accounting_journal_lines
                    WHEN (SELECT status FROM accounting_journals WHERE id=OLD.journal_id) <> 'draft'
                    BEGIN SELECT RAISE(ABORT,'posted accounting lines cannot be deleted'); END""")
                conn.execute("""CREATE TRIGGER trg_accounting_audit_no_update BEFORE UPDATE ON accounting_audit
                    BEGIN SELECT RAISE(ABORT,'accounting audit is immutable'); END""")
                conn.execute("""CREATE TRIGGER trg_accounting_audit_no_delete BEFORE DELETE ON accounting_audit
                    BEGIN SELECT RAISE(ABORT,'accounting audit is immutable'); END""")
                conn.execute("""CREATE TRIGGER trg_accounting_chart_no_delete
                    BEFORE DELETE ON chart_of_accounts
                    BEGIN SELECT RAISE(ABORT,'chart accounts must be deactivated, not deleted'); END""")
                conn.execute("""CREATE TRIGGER trg_accounting_system_account_structure
                    BEFORE UPDATE ON chart_of_accounts WHEN OLD.is_system=1 AND (
                        NEW.account_code<>OLD.account_code OR NEW.account_type<>OLD.account_type
                        OR NEW.normal_side<>OLD.normal_side
                        OR COALESCE(NEW.parent_account_id,'')<>COALESCE(OLD.parent_account_id,'')
                        OR NEW.is_system<>OLD.is_system OR NEW.is_postable<>OLD.is_postable
                        OR NEW.is_active<>OLD.is_active
                        OR NEW.required_party_role<>OLD.required_party_role
                    )
                    BEGIN SELECT RAISE(ABORT,'system chart account structure is immutable'); END""")
                conn.execute("INSERT INTO accounting_schema_migrations(version,applied_at,description) VALUES(1,?,?)",
                             (now_text, "ایجاد هسته دفترکل دوطرفه، کدینگ حساب‌ها، اسناد تغییرناپذیر و پیوند صندوق/بانک"))
                conn.execute("PRAGMA user_version=1")
                current = 1
            if current < 2:
                conn.execute("""CREATE TABLE IF NOT EXISTS cash_transactions(
                    id TEXT PRIMARY KEY,
                    transaction_no TEXT NOT NULL UNIQUE,
                    transaction_type TEXT NOT NULL CHECK(transaction_type IN ('receipt','payment')),
                    transaction_date TEXT NOT NULL,
                    jalali_date TEXT NOT NULL,
                    party_id TEXT NOT NULL DEFAULT '',
                    party_role TEXT NOT NULL DEFAULT '' CHECK(party_role IN ('','customer','supplier','cargo_owner')),
                    party_name_snapshot TEXT NOT NULL DEFAULT '',
                    financial_account_id TEXT NOT NULL,
                    ledger_account_id TEXT NOT NULL,
                    financial_account_title_snapshot TEXT NOT NULL,
                    amount_minor INTEGER NOT NULL CHECK(amount_minor > 0),
                    currency_code TEXT NOT NULL CHECK(currency_code IN ('IRR','IRT')),
                    method_code TEXT NOT NULL CHECK(method_code IN ('cash','bank_transfer','card_terminal','other')),
                    reference_no TEXT NOT NULL DEFAULT '',
                    description TEXT NOT NULL,
                    expense_account_id TEXT DEFAULT NULL,
                    journal_id TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL CHECK(status IN ('posted','reversed')),
                    reversal_journal_id TEXT,
                    idempotency_key TEXT UNIQUE,
                    created_at TEXT NOT NULL,
                    created_by_user_id TEXT NOT NULL,
                    reversed_at TEXT,
                    reversed_by_user_id TEXT,
                    reversal_reason TEXT NOT NULL DEFAULT '',
                    FOREIGN KEY(ledger_account_id) REFERENCES chart_of_accounts(id) ON DELETE RESTRICT,
                    FOREIGN KEY(expense_account_id) REFERENCES chart_of_accounts(id) ON DELETE RESTRICT,
                    FOREIGN KEY(journal_id) REFERENCES accounting_journals(id) ON DELETE RESTRICT,
                    FOREIGN KEY(reversal_journal_id) REFERENCES accounting_journals(id) ON DELETE RESTRICT
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_cash_transactions_date ON cash_transactions(transaction_date,created_at,transaction_no)")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_cash_transactions_party ON cash_transactions(party_id,transaction_date)")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_cash_transactions_account ON cash_transactions(financial_account_id,transaction_date)")
                conn.execute("""CREATE TABLE IF NOT EXISTS cash_transaction_allocations(
                    id TEXT PRIMARY KEY,
                    transaction_id TEXT NOT NULL,
                    allocation_type TEXT NOT NULL CHECK(allocation_type IN ('sales_invoice','purchase_invoice','cargo_owner_balance')),
                    document_id TEXT NOT NULL DEFAULT '',
                    document_no_snapshot TEXT NOT NULL DEFAULT '',
                    party_id TEXT NOT NULL,
                    party_name_snapshot TEXT NOT NULL,
                    amount_minor INTEGER NOT NULL CHECK(amount_minor > 0),
                    currency_code TEXT NOT NULL CHECK(currency_code IN ('IRR','IRT')),
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(transaction_id) REFERENCES cash_transactions(id) ON DELETE RESTRICT,
                    UNIQUE(transaction_id,allocation_type,document_id)
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_cash_allocations_document ON cash_transaction_allocations(allocation_type,document_id)")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_cash_allocations_party ON cash_transaction_allocations(party_id,created_at)")
                conn.execute("""CREATE TABLE IF NOT EXISTS accounting_source_documents(
                    document_type TEXT NOT NULL CHECK(document_type IN ('sales_invoice','purchase_invoice')),
                    document_id TEXT NOT NULL,
                    document_no_snapshot TEXT NOT NULL,
                    document_date TEXT NOT NULL,
                    party_id TEXT NOT NULL,
                    party_name_snapshot TEXT NOT NULL,
                    currency_code TEXT NOT NULL CHECK(currency_code IN ('IRR','IRT')),
                    original_amount_minor INTEGER NOT NULL CHECK(original_amount_minor >= 0),
                    created_at TEXT NOT NULL,
                    PRIMARY KEY(document_type,document_id)
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_accounting_source_documents_party ON accounting_source_documents(document_type,party_id,document_date)")
                conn.execute("""CREATE TABLE IF NOT EXISTS cash_advance_applications(
                    id TEXT PRIMARY KEY,
                    application_type TEXT NOT NULL CHECK(application_type IN ('customer_advance','supplier_advance')),
                    party_id TEXT NOT NULL,
                    party_name_snapshot TEXT NOT NULL,
                    document_type TEXT NOT NULL CHECK(document_type IN ('sales_invoice','purchase_invoice')),
                    document_id TEXT NOT NULL,
                    document_no_snapshot TEXT NOT NULL,
                    amount_minor INTEGER NOT NULL CHECK(amount_minor > 0),
                    currency_code TEXT NOT NULL CHECK(currency_code IN ('IRR','IRT')),
                    journal_id TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL,
                    created_by_user_id TEXT NOT NULL,
                    FOREIGN KEY(journal_id) REFERENCES accounting_journals(id) ON DELETE RESTRICT
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_cash_advance_applications_party ON cash_advance_applications(party_id,created_at)")
                conn.execute("CREATE TRIGGER IF NOT EXISTS trg_cash_advance_application_no_update BEFORE UPDATE ON cash_advance_applications BEGIN SELECT RAISE(ABORT,'advance application records are immutable'); END")
                conn.execute("CREATE TRIGGER IF NOT EXISTS trg_cash_advance_application_no_delete BEFORE DELETE ON cash_advance_applications BEGIN SELECT RAISE(ABORT,'advance application records are immutable'); END")
                conn.execute("CREATE TRIGGER IF NOT EXISTS trg_cash_transaction_no_delete BEFORE DELETE ON cash_transactions BEGIN SELECT RAISE(ABORT,'financial transactions cannot be deleted'); END")
                conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_cash_transaction_update_only_reverse
                    BEFORE UPDATE ON cash_transactions
                    WHEN NOT (
                        OLD.status='posted' AND NEW.status='reversed'
                        AND NEW.id=OLD.id AND NEW.transaction_no=OLD.transaction_no
                        AND NEW.transaction_type=OLD.transaction_type
                        AND NEW.transaction_date=OLD.transaction_date AND NEW.jalali_date=OLD.jalali_date
                        AND NEW.party_id=OLD.party_id AND NEW.party_role=OLD.party_role
                        AND NEW.party_name_snapshot=OLD.party_name_snapshot
                        AND NEW.financial_account_id=OLD.financial_account_id
                        AND NEW.ledger_account_id=OLD.ledger_account_id
                        AND NEW.financial_account_title_snapshot=OLD.financial_account_title_snapshot
                        AND NEW.amount_minor=OLD.amount_minor AND NEW.currency_code=OLD.currency_code
                        AND NEW.method_code=OLD.method_code AND NEW.reference_no=OLD.reference_no
                        AND NEW.description=OLD.description
                        AND COALESCE(NEW.expense_account_id,'')=COALESCE(OLD.expense_account_id,'')
                        AND NEW.journal_id=OLD.journal_id
                        AND NEW.idempotency_key IS OLD.idempotency_key
                        AND NEW.created_at=OLD.created_at AND NEW.created_by_user_id=OLD.created_by_user_id
                        AND NEW.reversal_journal_id IS NOT NULL AND NEW.reversed_at IS NOT NULL
                        AND NEW.reversed_by_user_id IS NOT NULL AND LENGTH(NEW.reversal_reason)>=3
                    )
                    BEGIN SELECT RAISE(ABORT,'financial transaction is immutable except for reversal'); END""")
                conn.execute("CREATE TRIGGER IF NOT EXISTS trg_cash_allocation_no_update BEFORE UPDATE ON cash_transaction_allocations BEGIN SELECT RAISE(ABORT,'financial allocations are immutable'); END")
                conn.execute("CREATE TRIGGER IF NOT EXISTS trg_cash_allocation_no_delete BEFORE DELETE ON cash_transaction_allocations BEGIN SELECT RAISE(ABORT,'financial allocations are immutable'); END")
                conn.execute("INSERT OR IGNORE INTO accounting_sequences(sequence_key,next_number) VALUES('cash_receipt',1)")
                conn.execute("INSERT OR IGNORE INTO accounting_sequences(sequence_key,next_number) VALUES('cash_payment',1)")
                conn.execute("INSERT INTO accounting_schema_migrations(version,applied_at,description) VALUES(2,?,?)",
                             (now_text, "افزودن اسناد دریافت و پرداخت قطعی، تخصیص وجوه، پیش‌دریافت و پیش‌پرداخت"))
                conn.execute("PRAGMA user_version=2")
                current = 2
            if current < 3:
                conn.execute("""CREATE TABLE IF NOT EXISTS cash_transaction_components(
                    id TEXT PRIMARY KEY,
                    transaction_id TEXT NOT NULL,
                    component_type TEXT NOT NULL CHECK(component_type IN ('cash','bank_transfer','card_terminal','cheque_received','cheque_issued','cheque_transfer')),
                    amount_minor INTEGER NOT NULL CHECK(amount_minor > 0),
                    currency_code TEXT NOT NULL CHECK(currency_code IN ('IRR','IRT')),
                    financial_account_id TEXT NOT NULL DEFAULT '',
                    ledger_account_id TEXT NOT NULL,
                    account_title_snapshot TEXT NOT NULL DEFAULT '',
                    cheque_id TEXT NOT NULL DEFAULT '',
                    cheque_number_snapshot TEXT NOT NULL DEFAULT '',
                    bank_name_snapshot TEXT NOT NULL DEFAULT '',
                    sayadi_id_snapshot TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(transaction_id) REFERENCES cash_transactions(id) ON DELETE RESTRICT,
                    FOREIGN KEY(ledger_account_id) REFERENCES chart_of_accounts(id) ON DELETE RESTRICT
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_cash_components_transaction ON cash_transaction_components(transaction_id,created_at,id)")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_cash_components_cheque ON cash_transaction_components(cheque_id) WHERE cheque_id <> ''")
                conn.execute("CREATE TRIGGER IF NOT EXISTS trg_cash_component_no_update BEFORE UPDATE ON cash_transaction_components BEGIN SELECT RAISE(ABORT,'financial components are immutable'); END")
                conn.execute("CREATE TRIGGER IF NOT EXISTS trg_cash_component_no_delete BEFORE DELETE ON cash_transaction_components BEGIN SELECT RAISE(ABORT,'financial components are immutable'); END")
                conn.execute("INSERT INTO accounting_schema_migrations(version,applied_at,description) VALUES(3,?,?)",
                             (now_text, "افزودن اجزای چندگانه دریافت و پرداخت شامل صندوق، بانک و چک"))
                conn.execute("PRAGMA user_version=3")
                current = 3
            if current < 4:
                # Generic advance accounts can carry a party subledger without
                # requiring that party to have one specific role. This additive
                # column preserves all existing account definitions and balances.
                columns = {row[1] for row in conn.execute("PRAGMA table_info(chart_of_accounts)").fetchall()}
                if "allow_any_party" not in columns:
                    conn.execute("ALTER TABLE chart_of_accounts ADD COLUMN allow_any_party INTEGER NOT NULL DEFAULT 0 CHECK(allow_any_party IN (0,1))")
                conn.execute("DROP TRIGGER IF EXISTS trg_accounting_journal_post_validation")
                conn.execute("""CREATE TRIGGER trg_accounting_journal_post_validation
                    BEFORE UPDATE OF status ON accounting_journals
                    WHEN OLD.status='draft' AND NEW.status='posted'
                    BEGIN
                        SELECT CASE WHEN (SELECT COUNT(*) FROM accounting_journal_lines WHERE journal_id=OLD.id) < 2
                            THEN RAISE(ABORT,'accounting journal needs at least two lines') END;
                        SELECT CASE WHEN
                            (SELECT COALESCE(SUM(debit_minor),0) FROM accounting_journal_lines WHERE journal_id=OLD.id) <= 0
                            OR (SELECT COALESCE(SUM(debit_minor),0) FROM accounting_journal_lines WHERE journal_id=OLD.id)
                             <> (SELECT COALESCE(SUM(credit_minor),0) FROM accounting_journal_lines WHERE journal_id=OLD.id)
                            THEN RAISE(ABORT,'accounting journal is not balanced') END;
                        SELECT CASE WHEN EXISTS(
                            SELECT 1 FROM accounting_journal_lines l JOIN chart_of_accounts a ON a.id=l.account_id
                            WHERE l.journal_id=OLD.id AND (a.is_postable<>1 OR
                                (a.is_active<>1 AND (SELECT source_type FROM accounting_journals WHERE id=OLD.id)<>'reversal'))
                        ) THEN RAISE(ABORT,'accounting journal contains inactive or non-postable accounts') END;
                        SELECT CASE WHEN EXISTS(
                            SELECT 1 FROM accounting_journal_lines l JOIN chart_of_accounts a ON a.id=l.account_id
                            WHERE l.journal_id=OLD.id
                              AND (a.required_party_role<>'' OR a.allow_any_party=1) AND l.party_id=''
                        ) THEN RAISE(ABORT,'accounting journal is missing a required party') END;
                    END""")
                conn.execute("INSERT INTO accounting_schema_migrations(version,applied_at,description) VALUES(4,?,?)",
                             (now_text, "افزودن تفصیلی عمومی اشخاص برای پیش‌دریافت و پیش‌پرداخت با هر سمت"))
                conn.execute("PRAGMA user_version=4")
                current = 4
            if current < 5:
                conn.execute("""CREATE TABLE IF NOT EXISTS cash_transaction_owner_allocations(
                    id TEXT PRIMARY KEY,
                    transaction_id TEXT NOT NULL,
                    commission_entry_id TEXT NOT NULL,
                    invoice_id TEXT NOT NULL,
                    consignment_id TEXT NOT NULL DEFAULT '',
                    invoice_no_snapshot TEXT NOT NULL DEFAULT '',
                    source_document_no_snapshot TEXT NOT NULL DEFAULT '',
                    source_payable_cap_minor INTEGER NOT NULL CHECK(source_payable_cap_minor >= 0),
                    amount_minor INTEGER NOT NULL CHECK(amount_minor > 0),
                    party_id TEXT NOT NULL,
                    party_name_snapshot TEXT NOT NULL,
                    currency_code TEXT NOT NULL CHECK(currency_code IN ('IRR','IRT')),
                    transaction_date TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    created_by_user_id TEXT NOT NULL,
                    FOREIGN KEY(transaction_id) REFERENCES cash_transactions(id) ON DELETE RESTRICT,
                    UNIQUE(transaction_id,commission_entry_id)
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_owner_allocations_source ON cash_transaction_owner_allocations(commission_entry_id,party_id,currency_code)")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_owner_allocations_party_date ON cash_transaction_owner_allocations(party_id,transaction_date,currency_code)")
                conn.execute("CREATE TRIGGER IF NOT EXISTS trg_owner_allocation_no_update BEFORE UPDATE ON cash_transaction_owner_allocations BEGIN SELECT RAISE(ABORT,'owner source allocations are immutable'); END")
                conn.execute("CREATE TRIGGER IF NOT EXISTS trg_owner_allocation_no_delete BEFORE DELETE ON cash_transaction_owner_allocations BEGIN SELECT RAISE(ABORT,'owner source allocations are immutable'); END")
                conn.execute("INSERT INTO accounting_schema_migrations(version,applied_at,description) VALUES(5,?,?)",
                             (now_text, "تفکیک تغییرناپذیر پرداخت صاحب بار به تفکیک فاکتور و منبع محموله"))
                conn.execute("PRAGMA user_version=5")
                current = 5
            if current < 6:
                conn.execute("""CREATE TABLE IF NOT EXISTS accounting_owner_sync_state(
                    sync_kind TEXT NOT NULL CHECK(sync_kind IN ('commission','consignment_transport')),
                    source_id TEXT NOT NULL,
                    party_id TEXT NOT NULL,
                    party_name_snapshot TEXT NOT NULL DEFAULT '',
                    consignment_id TEXT NOT NULL DEFAULT '',
                    consignment_no_snapshot TEXT NOT NULL DEFAULT '',
                    currency_code TEXT NOT NULL CHECK(currency_code IN ('IRR','IRT')),
                    posted_amount_minor INTEGER NOT NULL DEFAULT 0,
                    revision_no INTEGER NOT NULL DEFAULT 0 CHECK(revision_no >= 0),
                    document_date TEXT NOT NULL DEFAULT '',
                    jalali_date TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(sync_kind,source_id)
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_owner_sync_party ON accounting_owner_sync_state(party_id,currency_code,sync_kind)")
                conn.execute("""CREATE TABLE IF NOT EXISTS accounting_owner_cost_deductions(
                    id TEXT PRIMARY KEY,
                    source_type TEXT NOT NULL CHECK(source_type IN ('consignment_transport','cash_expense')),
                    source_id TEXT NOT NULL,
                    revision_no INTEGER NOT NULL CHECK(revision_no >= 1),
                    party_id TEXT NOT NULL,
                    party_name_snapshot TEXT NOT NULL,
                    consignment_id TEXT NOT NULL DEFAULT '',
                    consignment_no_snapshot TEXT NOT NULL DEFAULT '',
                    title_snapshot TEXT NOT NULL,
                    amount_minor INTEGER NOT NULL CHECK(amount_minor <> 0),
                    currency_code TEXT NOT NULL CHECK(currency_code IN ('IRR','IRT')),
                    document_date TEXT NOT NULL,
                    jalali_date TEXT NOT NULL,
                    journal_id TEXT NOT NULL,
                    transaction_id TEXT,
                    created_at TEXT NOT NULL,
                    created_by_user_id TEXT NOT NULL,
                    FOREIGN KEY(journal_id) REFERENCES accounting_journals(id) ON DELETE RESTRICT,
                    FOREIGN KEY(transaction_id) REFERENCES cash_transactions(id) ON DELETE RESTRICT,
                    UNIQUE(source_type,source_id,revision_no)
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_owner_cost_party_date ON accounting_owner_cost_deductions(party_id,currency_code,document_date)")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_owner_cost_consignment ON accounting_owner_cost_deductions(consignment_id,currency_code,document_date)")
                conn.execute("CREATE TRIGGER IF NOT EXISTS trg_owner_cost_no_update BEFORE UPDATE ON accounting_owner_cost_deductions BEGIN SELECT RAISE(ABORT,'owner cost deduction history is immutable'); END")
                conn.execute("CREATE TRIGGER IF NOT EXISTS trg_owner_cost_no_delete BEFORE DELETE ON accounting_owner_cost_deductions BEGIN SELECT RAISE(ABORT,'owner cost deduction history is immutable'); END")
                conn.execute("INSERT INTO accounting_schema_migrations(version,applied_at,description) VALUES(6,?,?)",
                             (now_text, "ثبت سهم قطعی صاحب بار و هزینه‌های کاهنده به‌صورت گردش حساب قابل ردیابی"))
                conn.execute("PRAGMA user_version=6")
                current = 6
            if current < 7:
                conn.execute("""CREATE TABLE IF NOT EXISTS accounting_sales_classification_state(
                    invoice_id TEXT PRIMARY KEY,
                    currency_code TEXT NOT NULL CHECK(currency_code IN ('IRR','IRT')),
                    store_sales_minor INTEGER NOT NULL DEFAULT 0,
                    commission_revenue_minor INTEGER NOT NULL DEFAULT 0,
                    customer_freight_minor INTEGER NOT NULL DEFAULT 0,
                    output_vat_minor INTEGER NOT NULL DEFAULT 0,
                    last_journal_id TEXT,
                    revision_no INTEGER NOT NULL DEFAULT 0 CHECK(revision_no >= 0),
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY(last_journal_id) REFERENCES accounting_journals(id) ON DELETE RESTRICT
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_sales_classification_currency ON accounting_sales_classification_state(currency_code,updated_at)")
                conn.execute("INSERT INTO accounting_schema_migrations(version,applied_at,description) VALUES(7,?,?)",
                             (now_text, "تفکیک idempotent درآمد فروش فروشگاه، حق‌العمل، حمل دریافتی و مالیات خروجی"))
                conn.execute("PRAGMA user_version=7")
                current = 7
            if current < 8:
                # Own-bank transfers are first-class operational records. Their
                # balanced journal moves value between two bank ledgers without
                # creating revenue, expense, or a duplicate cash transaction.
                conn.execute("""CREATE TABLE IF NOT EXISTS bank_transfer_records(
                    id TEXT PRIMARY KEY,
                    transfer_no TEXT NOT NULL UNIQUE,
                    source_bank_account_id TEXT NOT NULL,
                    destination_bank_account_id TEXT NOT NULL,
                    amount_minor INTEGER NOT NULL CHECK(amount_minor > 0),
                    currency_code TEXT NOT NULL CHECK(currency_code IN ('IRR','IRT')),
                    transfer_date TEXT NOT NULL,
                    jalali_date TEXT NOT NULL,
                    reference_no TEXT NOT NULL DEFAULT '',
                    description TEXT NOT NULL,
                    journal_id TEXT NOT NULL UNIQUE,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL,
                    created_by_user_id TEXT NOT NULL,
                    FOREIGN KEY(journal_id) REFERENCES accounting_journals(id) ON DELETE RESTRICT
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_bank_transfer_date ON bank_transfer_records(transfer_date,created_at)")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_bank_transfer_source ON bank_transfer_records(source_bank_account_id,transfer_date)")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_bank_transfer_destination ON bank_transfer_records(destination_bank_account_id,transfer_date)")
                conn.execute("INSERT OR IGNORE INTO accounting_sequences(sequence_key,next_number) VALUES('bank_transfer',1)")
                conn.execute("INSERT OR IGNORE INTO accounting_schema_migrations(version,applied_at,description) VALUES(8,?,?)",
                             (now_text, "ثبت انتقال داخلی بین حساب‌های بانکی با کنترل موجودی، سند دوطرفه و جلوگیری از ثبت تکراری"))
                conn.execute("PRAGMA user_version=8")
                current = 8
            if current < 9:
                # Lifecycle actions never erase a cash transaction.  This
                # append-only chain explains why a source transaction stopped
                # affecting the active ledger and, for amendments, which new
                # transaction replaced it.
                conn.execute("""CREATE TABLE IF NOT EXISTS cash_transaction_lifecycle_events(
                    id TEXT PRIMARY KEY,
                    transaction_id TEXT NOT NULL,
                    event_type TEXT NOT NULL CHECK(event_type IN ('deleted','edited','edit_failed')),
                    actor_user_id TEXT NOT NULL,
                    occurred_at TEXT NOT NULL,
                    reason TEXT NOT NULL DEFAULT '',
                    replacement_transaction_id TEXT,
                    before_json TEXT NOT NULL DEFAULT '{}',
                    after_json TEXT NOT NULL DEFAULT '{}',
                    FOREIGN KEY(transaction_id) REFERENCES cash_transactions(id) ON DELETE RESTRICT,
                    FOREIGN KEY(replacement_transaction_id) REFERENCES cash_transactions(id) ON DELETE RESTRICT
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_cash_lifecycle_transaction ON cash_transaction_lifecycle_events(transaction_id,occurred_at,id)")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_cash_lifecycle_replacement ON cash_transaction_lifecycle_events(replacement_transaction_id,occurred_at,id)")
                conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_cash_lifecycle_no_update
                    BEFORE UPDATE ON cash_transaction_lifecycle_events BEGIN
                    SELECT RAISE(ABORT,'cash transaction lifecycle history is immutable'); END""")
                conn.execute("""CREATE TRIGGER IF NOT EXISTS trg_cash_lifecycle_no_delete
                    BEFORE DELETE ON cash_transaction_lifecycle_events BEGIN
                    SELECT RAISE(ABORT,'cash transaction lifecycle history is immutable'); END""")
                conn.execute("INSERT OR IGNORE INTO accounting_schema_migrations(version,applied_at,description) VALUES(9,?,?)",
                             (now_text, "ثبت غیرقابل‌حذف زنجیرهٔ حذف منطقی و ویرایش اسناد دریافت/پرداخت"))
                conn.execute("PRAGMA user_version=9")
                current = 9
            if current < 10:
                # Customer-club purchase credit is a real customer liability,
                # separate from invoice discounts and ordinary cash advances.
                conn.execute("""CREATE TABLE IF NOT EXISTS customer_club_credit_applications(
                    id TEXT PRIMARY KEY,
                    invoice_id TEXT NOT NULL,
                    application_sequence INTEGER NOT NULL CHECK(application_sequence >= 1),
                    invoice_no_snapshot TEXT NOT NULL,
                    party_id TEXT NOT NULL,
                    party_name_snapshot TEXT NOT NULL,
                    amount_minor INTEGER NOT NULL CHECK(amount_minor > 0),
                    currency_code TEXT NOT NULL CHECK(currency_code IN ('IRR','IRT')),
                    journal_id TEXT NOT NULL UNIQUE,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL,
                    created_by_user_id TEXT NOT NULL,
                    FOREIGN KEY(journal_id) REFERENCES accounting_journals(id) ON DELETE RESTRICT,
                    UNIQUE(invoice_id,application_sequence)
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_club_credit_invoice ON customer_club_credit_applications(invoice_id,application_sequence)")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_club_credit_party ON customer_club_credit_applications(party_id,currency_code,created_at)")
                conn.execute("CREATE TRIGGER IF NOT EXISTS trg_club_credit_app_no_update BEFORE UPDATE ON customer_club_credit_applications BEGIN SELECT RAISE(ABORT,'customer club credit application history is immutable'); END")
                conn.execute("CREATE TRIGGER IF NOT EXISTS trg_club_credit_app_no_delete BEFORE DELETE ON customer_club_credit_applications BEGIN SELECT RAISE(ABORT,'customer club credit application history is immutable'); END")
                conn.execute("INSERT OR IGNORE INTO accounting_schema_migrations(version,applied_at,description) VALUES(10,?,?)",
                             (now_text, "دفتر immutable تخصیص اعتبار خرید باشگاه به فاکتور و ثبت اثر دوطرفه در دفترکل"))
                conn.execute("PRAGMA user_version=10")
                current = 10
            if current < 11:
                # Brokerage payouts use the existing cash/payment journal, while
                # their invoice-level allocations remain in the sales subledger.
                conn.execute("INSERT OR IGNORE INTO accounting_schema_migrations(version,applied_at,description) VALUES(11,?,?)",
                             (now_text, "افزودن حساب‌های مستقل بدهی و هزینه پورسانت واسطه‌گرها"))
                conn.execute("PRAGMA user_version=11")
                current = 11
            if current < 12:
                conn.execute("""CREATE TABLE IF NOT EXISTS accounting_tax_register(
                    id TEXT PRIMARY KEY,
                    source_key TEXT NOT NULL UNIQUE,
                    document_type TEXT NOT NULL CHECK(document_type IN ('purchase_invoice','purchase_return','sales_invoice','sales_return')),
                    document_id TEXT NOT NULL,
                    document_no_snapshot TEXT NOT NULL,
                    document_date TEXT NOT NULL,
                    party_id TEXT NOT NULL DEFAULT '',
                    party_name_snapshot TEXT NOT NULL DEFAULT '',
                    currency_code TEXT NOT NULL CHECK(currency_code IN ('IRR','IRT')),
                    input_creditable_minor INTEGER NOT NULL DEFAULT 0,
                    input_noncreditable_minor INTEGER NOT NULL DEFAULT 0,
                    output_vat_minor INTEGER NOT NULL DEFAULT 0,
                    noncredit_treatment TEXT NOT NULL DEFAULT '',
                    account_net_json TEXT NOT NULL DEFAULT '{}',
                    snapshot_hash TEXT NOT NULL,
                    journal_id TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    created_by_user_id TEXT NOT NULL
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_tax_register_date ON accounting_tax_register(document_date,document_type,created_at)")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_tax_register_party ON accounting_tax_register(party_id,document_date)")
                conn.execute("CREATE TRIGGER IF NOT EXISTS trg_tax_register_no_update BEFORE UPDATE ON accounting_tax_register BEGIN SELECT RAISE(ABORT,'tax register rows are immutable'); END")
                conn.execute("CREATE TRIGGER IF NOT EXISTS trg_tax_register_no_delete BEFORE DELETE ON accounting_tax_register BEGIN SELECT RAISE(ABORT,'tax register rows are immutable'); END")
                conn.execute("INSERT OR IGNORE INTO accounting_schema_migrations(version,applied_at,description) VALUES(12,?,?)",
                             (now_text, "افزودن دفتر مستقل و تغییرناپذیر اسناد مالیاتی و سوابق اصلاح مالیات"))
                conn.execute("PRAGMA user_version=12")
            self._seed_chart(conn, now_text)

    @staticmethod
    def _seed_chart(conn, now_text):
        """Seed a conservative base chart; no balances or operational postings are fabricated."""
        rows = [
            ("1000", "دارایی‌ها", "asset", "debit", None, 0, ""),
            ("1100", "دارایی‌های جاری", "asset", "debit", "1000", 0, ""),
            ("1110", "صندوق‌ها", "asset", "debit", "1100", 0, ""),
            ("1120", "حساب‌های بانکی", "asset", "debit", "1100", 0, ""),
            ("1130", "حساب‌های دریافتنی مشتریان", "asset", "debit", "1100", 1, "customer"),
            ("1140", "موجودی کالا", "asset", "debit", "1100", 0, ""),
            ("1141", "موجودی کالای متعلق به فروشگاه", "asset", "debit", "1140", 1, ""),
            ("1150", "سایر دارایی‌های جاری", "asset", "debit", "1100", 1, ""),
            ("1160", "خرید قطعی در انتظار طبقه‌بندی حسابداری", "asset", "debit", "1100", 1, ""),
            ("1170", "پیش‌پرداخت به تأمین‌کنندگان", "asset", "debit", "1100", 1, "supplier"),
            ("1180", "چک‌های دریافتنی در اختیار فروشگاه", "asset", "debit", "1100", 1, ""),
            ("1190", "پیش‌پرداخت به اشخاص", "asset", "debit", "1100", 1, ""),
            ("1195", "مالیات ارزش افزوده خرید قابل اعتبار", "asset", "debit", "1100", 1, ""),
            ("1196", "مالیات خرید غیرقابل اعتبار در انتظار طبقه‌بندی", "asset", "debit", "1100", 1, ""),
            ("2000", "بدهی‌ها", "liability", "credit", None, 0, ""),
            ("2100", "بدهی به تأمین‌کنندگان", "liability", "credit", "2000", 1, "supplier"),
            ("2120", "چک‌های پرداختنی صادرشده", "liability", "credit", "2000", 1, ""),
            ("2200", "بدهی به صاحبان بار", "liability", "credit", "2000", 1, "cargo_owner"),
            ("2210", "بدهی به واسطه‌گرها", "liability", "credit", "2000", 1, ""),
            ("2300", "پیش‌دریافت از مشتریان", "liability", "credit", "2000", 1, "customer"),
            ("2310", "پیش‌دریافت از اشخاص", "liability", "credit", "2000", 1, ""),
            ("2320", "اعتبار خرید باشگاه مشتریان", "liability", "credit", "2000", 1, "customer"),
            ("2400", "مالیات بر ارزش افزوده پرداختنی", "liability", "credit", "2000", 0, ""),
            ("2410", "مالیات بر ارزش افزوده فروش", "liability", "credit", "2400", 1, ""),
            ("2500", "فروش قطعی در انتظار تفکیک سهم صاحب بار و فروشگاه", "liability", "credit", "2000", 1, ""),
            ("3000", "حقوق مالکانه", "equity", "credit", None, 0, ""),
            ("3100", "سرمایه و مانده افتتاحیه", "equity", "credit", "3000", 1, ""),
            ("4000", "درآمدها", "revenue", "credit", None, 0, ""),
            ("4100", "درآمد حق‌العمل", "revenue", "credit", "4000", 1, ""),
            ("4200", "سایر درآمدها", "revenue", "credit", "4000", 1, ""),
            ("4210", "درآمد فروش موجودی فروشگاه", "revenue", "credit", "4000", 1, ""),
            ("4220", "درآمد حمل دریافت‌شده از مشتری", "revenue", "credit", "4000", 1, ""),
            ("5000", "هزینه‌ها", "expense", "debit", None, 0, ""),
            ("5100", "هزینه حمل و جابه‌جایی فروشگاه", "expense", "debit", "5000", 1, ""),
            ("5250", "بهای تمام‌شده کالای فروش‌رفته", "expense", "debit", "5000", 1, ""),
            ("5200", "هزینه‌های عملیاتی", "expense", "debit", "5000", 1, ""),
            ("5300", "سایر هزینه‌ها", "expense", "debit", "5000", 1, ""),
            ("5310", "هزینه پاداش و اعتبار باشگاه مشتریان", "expense", "debit", "5300", 1, ""),
            ("5320", "هزینه پورسانت واسطه‌گرها", "expense", "debit", "5300", 1, ""),
            ("5330", "هزینه ضایعات و کسری انبار", "expense", "debit", "5300", 1, ""),
            ("5340", "هزینه مالیات خرید غیرقابل اعتبار", "expense", "debit", "5300", 1, ""),
            ("5350", "مابه‌التفاوت بهای دفتری و اعتبار برگشت خرید", "expense", "debit", "5300", 1, ""),
            ("4230", "درآمد اضافه انبارگردانی و تعدیلات موجودی", "revenue", "credit", "4000", 1, ""),
        ]
        code_to_id = {}
        for code, name, account_type, normal_side, parent_code, postable, party_role in rows:
            account_id = "system-account-{}".format(code)
            code_to_id[code] = account_id
            parent_id = code_to_id.get(parent_code) if parent_code else None
            conn.execute("""INSERT OR IGNORE INTO chart_of_accounts(
                id,account_code,account_name,account_type,normal_side,parent_account_id,
                is_system,is_postable,is_active,required_party_role,created_at,created_by_user_id,
                updated_at,updated_by_user_id,allow_any_party)
                VALUES(?,?,?,?,?,?,1,?,1,? ,?,'system',?,'system',?)""",
                (account_id, code, name, account_type, normal_side, parent_id, postable,
                 party_role, now_text, now_text, 1 if code in ("1190", "2310", "2210") else 0))
        # Keep the broker payable detailed by party without assigning it to the
        # cargo-owner-only control account.
        conn.execute("UPDATE chart_of_accounts SET allow_any_party=1 WHERE account_code IN ('1190','2310','2210')")

    def close(self):
        self.connection.close()


class AccountingService(object):
    """Validated double-entry journal and subledger queries."""

    def __init__(self, database, party_service=None, financial_setup_service=None,
                 identity_service=None):
        self.database = database
        self.party_service = party_service
        self.financial_setup_service = financial_setup_service
        # Set after identity setup is initialized when construction order
        # requires it.  Edit/delete endpoints fail closed without this service.
        self.identity_service = identity_service

    def is_system_owner(self, actor_user_id):
        """Return whether an active identity account is the immutable system owner."""
        actor = str(actor_user_id or "").strip()
        identity = getattr(self, "identity_service", None)
        database = getattr(identity, "database", None)
        if not actor or database is None:
            return False
        try:
            with database.read() as conn:
                row = conn.execute(
                    "SELECT 1 FROM users WHERE id=? AND status='active' AND is_system_owner=1",
                    (actor,),
                ).fetchone()
            return bool(row)
        except Exception:
            return False

    def _require_system_owner(self, actor_user_id):
        if not self.is_system_owner(actor_user_id):
            raise AccountingValidationError(
                "ویرایش یا حذف سند دریافت/پرداخت فقط با حساب فعال مدیر اصلی مجاز است."
            )

    @staticmethod
    def _cash_transaction_lifecycle_snapshot(transaction):
        item = dict(transaction or {})
        fields = (
            "id", "transaction_no", "transaction_type", "status", "transaction_date",
            "jalali_date", "party_id", "party_role", "party_name_snapshot",
            "financial_account_id", "financial_account_title_snapshot", "amount_minor",
            "currency_code", "method_code", "reference_no", "description",
            "expense_account_id", "journal_id", "created_at", "created_by_user_id",
        )
        snapshot = {key: item.get(key) for key in fields}
        snapshot["components"] = [dict(row) for row in item.get("components", ())]
        snapshot["allocations"] = [dict(row) for row in item.get("allocations", ())]
        snapshot["owner_allocations"] = [dict(row) for row in item.get("owner_allocations", ())]
        owner_cost = item.get("owner_cost_deduction") or {}
        snapshot["owner_cost_deduction"] = {
            key: owner_cost.get(key) for key in (
                "party_id", "party_name_snapshot", "consignment_id",
                "consignment_no_snapshot", "title_snapshot", "amount_minor", "currency_code",
            )
        } if owner_cost else {}
        return snapshot

    @staticmethod
    def _insert_cash_lifecycle_event(conn, transaction_id, event_type, actor_user_id,
                                     occurred_at, reason="", replacement_transaction_id="",
                                     before=None, after=None):
        conn.execute("""INSERT INTO cash_transaction_lifecycle_events(
            id,transaction_id,event_type,actor_user_id,occurred_at,reason,
            replacement_transaction_id,before_json,after_json)
            VALUES(?,?,?,?,?,?,?,?,?)""",
            (_new_id(), str(transaction_id), str(event_type), str(actor_user_id),
             str(occurred_at), str(reason or ""), (str(replacement_transaction_id) if replacement_transaction_id else None),
             _json(before), _json(after)))

    def get_cash_transaction_lifecycle_history(self, transaction_id):
        """Return the complete connected, immutable lifecycle chain for any version."""
        key = str(transaction_id or "").strip()
        if not key:
            return []
        seen_transactions = {key}
        events_by_id = {}
        # Walk source -> replacement links in both directions so opening any
        # version shows the entire chain, including edits after a first replacement.
        while True:
            transaction_ids = sorted(seen_transactions)
            placeholders = ",".join("?" for _ in transaction_ids)
            rows = self.database.connection.execute(
                """SELECT * FROM cash_transaction_lifecycle_events
                   WHERE transaction_id IN ({0}) OR replacement_transaction_id IN ({0})
                   ORDER BY occurred_at ASC,id ASC""".format(placeholders),
                tuple(transaction_ids) + tuple(transaction_ids),
            ).fetchall()
            added_transaction = False
            for raw in rows:
                item = dict(raw)
                event_id = str(item.get("id") or "")
                if event_id:
                    events_by_id[event_id] = item
                for linked in (item.get("transaction_id"), item.get("replacement_transaction_id")):
                    linked = str(linked or "").strip()
                    if linked and linked not in seen_transactions:
                        seen_transactions.add(linked)
                        added_transaction = True
            if not added_transaction:
                break
        result = []
        for item in sorted(events_by_id.values(), key=lambda row: (str(row.get("occurred_at") or ""), str(row.get("id") or ""))):
            for field in ("before_json", "after_json"):
                try:
                    item[field.replace("_json", "")] = json.loads(item.get(field) or "{}")
                except (TypeError, ValueError):
                    item[field.replace("_json", "")] = {}
            source_id = str(item.get("transaction_id") or "")
            source = self.database.connection.execute(
                "SELECT transaction_no FROM cash_transactions WHERE id=?", (source_id,)
            ).fetchone() if source_id else None
            item["source_transaction_no"] = str(source["transaction_no"] or "") if source else ""
            replacement_id = str(item.get("replacement_transaction_id") or "")
            replacement = self.database.connection.execute(
                "SELECT transaction_no FROM cash_transactions WHERE id=?", (replacement_id,)
            ).fetchone() if replacement_id else None
            item["replacement_transaction_no"] = str(replacement["transaction_no"] or "") if replacement else ""
            result.append(item)
        return result

    def _assert_period_open(self, gregorian_text):
        """سند متعلق به سال مالی بسته‌شده فقط‌خواندنی است (منطق مشترک در fiscal_lock)."""
        from .fiscal_lock import assert_fiscal_period_open
        assert_fiscal_period_open(self.database, gregorian_text, AccountingValidationError)

    def list_accounts(self, active_only=True, include_groups=True):
        sql = "SELECT * FROM chart_of_accounts"
        where = []
        if active_only:
            where.append("is_active=1")
        if not include_groups:
            where.append("is_postable=1")
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY account_code"
        return [dict(row) for row in self.database.connection.execute(sql).fetchall()]

    def get_account(self, account_id):
        row = self.database.connection.execute(
            "SELECT * FROM chart_of_accounts WHERE id=?", (str(account_id),)
        ).fetchone()
        return dict(row) if row else None

    def create_account(self, payload, actor_user_id):
        data = dict(payload or {})
        code = str(data.get("account_code") or "").strip()
        name = str(data.get("account_name") or "").strip()
        account_type = str(data.get("account_type") or "").strip()
        normal_side = str(data.get("normal_side") or "").strip()
        parent_id = str(data.get("parent_account_id") or "").strip() or None
        party_role = str(data.get("required_party_role") or "").strip()
        if not code or len(code) > 24 or not code.isalnum():
            raise AccountingValidationError("کد حساب باید غیرخالی و فقط شامل حروف یا ارقام باشد.")
        if not name or len(name) > 160:
            raise AccountingValidationError("عنوان حساب را به‌درستی وارد کنید.")
        if account_type not in ACCOUNT_TYPES or normal_side not in NORMAL_SIDES:
            raise AccountingValidationError("نوع یا ماهیت حساب معتبر نیست.")
        expected_side = "debit" if account_type in ("asset", "expense") else "credit"
        if normal_side != expected_side:
            raise AccountingValidationError("ماهیت حساب با نوع حساب سازگار نیست.")
        if party_role not in ("", "customer", "supplier", "cargo_owner"):
            raise AccountingValidationError("نقش تفصیلی حساب معتبر نیست.")
        if not actor_user_id:
            raise AccountingValidationError("کاربر ثبت‌کننده مشخص نیست.")
        if parent_id:
            parent = self.get_account(parent_id)
            if not parent or not parent["is_active"] or parent["is_postable"]:
                raise AccountingValidationError("حساب مادر باید یک حساب گروهی فعال باشد.")
            if parent["account_type"] != account_type:
                raise AccountingValidationError("نوع حساب زیرمجموعه باید با حساب مادر یکسان باشد.")
        now = _now_text()
        account_id = _new_id()
        with self.database.transaction() as conn:
            conn.execute("""INSERT INTO chart_of_accounts(
                id,account_code,account_name,account_type,normal_side,parent_account_id,
                is_system,is_postable,is_active,required_party_role,created_at,created_by_user_id,
                updated_at,updated_by_user_id)
                VALUES(?,?,?,?,?,?,0,1,1,?,?,?,?,?)""",
                (account_id, code, name, account_type, normal_side, parent_id, party_role,
                 now, str(actor_user_id), now, str(actor_user_id)))
            self._audit(conn, "", account_id, actor_user_id, "account.created", {"code": code, "name": name})
        return self.get_account(account_id)

    def deactivate_account(self, account_id, actor_user_id):
        account = self.get_account(account_id)
        if not account:
            raise AccountingValidationError("حساب موردنظر پیدا نشد.")
        if account["is_system"]:
            raise AccountingValidationError("حساب‌های پایه سیستم حذف یا غیرفعال نمی‌شوند.")
        children = self.database.connection.execute(
            "SELECT COUNT(*) FROM chart_of_accounts WHERE parent_account_id=? AND is_active=1", (account_id,)
        ).fetchone()[0]
        if children:
            raise AccountingValidationError("ابتدا زیرحساب‌های فعال را غیرفعال کنید.")
        count = self.database.connection.execute(
            "SELECT COUNT(*) FROM accounting_journal_lines WHERE account_id=?", (account_id,)
        ).fetchone()[0]
        if count:
            with self.database.transaction() as conn:
                conn.execute("UPDATE chart_of_accounts SET is_active=0,updated_at=?,updated_by_user_id=? WHERE id=?",
                             (_now_text(), str(actor_user_id), account_id))
                self._audit(conn, "", account_id, actor_user_id, "account.deactivated", {"references": count})
            return
        with self.database.transaction() as conn:
            conn.execute("UPDATE chart_of_accounts SET is_active=0,updated_at=?,updated_by_user_id=? WHERE id=?",
                         (_now_text(), str(actor_user_id), account_id))
            self._audit(conn, "", account_id, actor_user_id, "account.deactivated", {})

    def link_financial_account(self, financial_account_id, kind, title, actor_user_id):
        financial_account_id = str(financial_account_id or "").strip()
        kind = str(kind or "").strip()
        title = str(title or "").strip()
        if not financial_account_id or kind not in ("cashbox", "bank") or not title:
            raise AccountingValidationError("اطلاعات صندوق یا بانک برای پیوند حسابداری کامل نیست.")
        existing = self.database.connection.execute(
            "SELECT l.*,a.account_code FROM financial_account_ledger_links l "
            "JOIN chart_of_accounts a ON a.id=l.ledger_account_id WHERE financial_account_id=?",
            (financial_account_id,),
        ).fetchone()
        if existing:
            if existing["financial_account_kind"] != kind:
                raise AccountingValidationError("نوع حساب مالی با پیوند ثبت‌شده ناسازگار است.")
            if existing["financial_account_title_snapshot"] != title:
                now = _now_text()
                with self.database.transaction() as conn:
                    conn.execute("UPDATE financial_account_ledger_links SET financial_account_title_snapshot=? WHERE financial_account_id=?",
                                 (title, financial_account_id))
                    conn.execute("UPDATE chart_of_accounts SET account_name=?,updated_at=?,updated_by_user_id=? WHERE id=?",
                                 (title, now, str(actor_user_id), existing["ledger_account_id"]))
                    self._audit(conn, "", existing["ledger_account_id"], actor_user_id,
                                "financial_account.title_synced", {"title": title})
            return dict(self.database.connection.execute(
                "SELECT l.*,a.account_code FROM financial_account_ledger_links l "
                "JOIN chart_of_accounts a ON a.id=l.ledger_account_id WHERE financial_account_id=?",
                (financial_account_id,),
            ).fetchone())
        parent_code = "1110" if kind == "cashbox" else "1120"
        parent = self.database.connection.execute(
            "SELECT id FROM chart_of_accounts WHERE account_code=?", (parent_code,)
        ).fetchone()
        if not parent:
            raise AccountingValidationError("حساب مادر صندوق یا بانک در کدینگ پیدا نشد.")
        prefix = "111" if kind == "cashbox" else "112"
        account_id = "financial-account-{}".format(financial_account_id)
        now = _now_text()
        with self.database.transaction() as conn:
            existing_code = conn.execute("SELECT account_code FROM chart_of_accounts WHERE id=?", (account_id,)).fetchone()
            if existing_code:
                account_code = existing_code[0]
            else:
                row = conn.execute(
                    "SELECT COALESCE(MAX(CAST(SUBSTR(account_code,4) AS INTEGER)),0) "
                    "FROM chart_of_accounts WHERE account_code LIKE ? AND LENGTH(account_code)=6",
                    (prefix + "%",),
                ).fetchone()
                account_code = "{}{:03d}".format(prefix, int(row[0]) + 1)
                conn.execute("""INSERT INTO chart_of_accounts(
                    id,account_code,account_name,account_type,normal_side,parent_account_id,
                    is_system,is_postable,is_active,required_party_role,created_at,created_by_user_id,
                    updated_at,updated_by_user_id)
                    VALUES(?,?,?,'asset','debit',?,1,1,1,'',?,'system',?,'system')""",
                    (account_id, account_code, title, parent["id"], now, now))
            conn.execute("""INSERT INTO financial_account_ledger_links(
                financial_account_id,financial_account_kind,financial_account_title_snapshot,
                ledger_account_id,created_at,created_by_user_id) VALUES(?,?,?,?,?,?)""",
                (financial_account_id, kind, title, account_id, now, str(actor_user_id)))
            self._audit(conn, "", account_id, actor_user_id, "financial_account.linked",
                         {"financial_account_id": financial_account_id, "kind": kind, "title": title})
        return dict(self.database.connection.execute(
            "SELECT l.*,a.account_code FROM financial_account_ledger_links l "
            "JOIN chart_of_accounts a ON a.id=l.ledger_account_id WHERE financial_account_id=?",
            (financial_account_id,),
        ).fetchone())

    def sync_financial_setup_accounts(self, financial_accounts, actor_user_id="system"):
        """Link current cash/bank accounts and import immutable opening balances once.

        Every non-zero opening balance becomes a balanced, posted journal with a
        stable idempotency key. The original finance.sqlite3 rows remain unchanged.
        """
        from rasme_kasebi_persian.core.jalali import format_jalali
        results = []
        for item in list(financial_accounts or ()):
            account_id = str(item.get("id") or "").strip()
            if not account_id:
                continue
            link = self.link_financial_account(
                account_id, item.get("account_kind"), item.get("title"), actor_user_id,
            )
            amount = self._minor(item.get("opening_amount") or 0)
            if amount <= 0:
                results.append({"financial_account_id": account_id, "ledger_account_id": link["ledger_account_id"],
                                "opening_journal_id": None, "status": "بدون مانده افتتاحیه"})
                continue
            currency = str(item.get("opening_currency") or "").upper()
            if currency not in CURRENCIES:
                raise AccountingValidationError("واحد پول مانده افتتاحیه صندوق یا بانک معتبر نیست.")
            gregorian_date = str(item.get("opening_date") or "").strip()
            try:
                date_value = datetime.strptime(gregorian_date, "%Y-%m-%d").date()
            except ValueError:
                raise AccountingValidationError("تاریخ مانده افتتاحیه صندوق یا بانک معتبر نیست.")
            jalali_date = format_jalali(date_value, persian_digits=True)
            source_key = "financial_setup:opening_balance:{}".format(account_id)
            journal = self.create_draft_journal({
                "jalali_date": jalali_date,
                "gregorian_date": gregorian_date,
                "description": "ثبت مانده افتتاحیه {}".format(item.get("title") or "صندوق/بانک"),
                "source_module": "financial_setup",
                "source_type": "opening_balance",
                "source_id": account_id,
                "source_document_no_snapshot": str(item.get("title") or ""),
                "currency_code": currency,
                "idempotency_key": source_key,
                "lines": [
                    {"account_id": link["ledger_account_id"], "debit_minor": amount,
                     "description": "مانده افتتاحیه صندوق/بانک"},
                    {"account_id": "system-account-3100", "credit_minor": amount,
                     "description": "طرف مقابل مانده افتتاحیه"},
                ],
            }, actor_user_id)
            if journal["status"] == "draft":
                journal = self.post_journal(journal["id"], actor_user_id)
            results.append({"financial_account_id": account_id, "ledger_account_id": link["ledger_account_id"],
                            "opening_journal_id": journal["id"], "status": journal["status"]})
        return results

    def list_financial_account_links(self):
        rows = self.database.connection.execute(
            "SELECT l.*,a.account_code,a.account_name FROM financial_account_ledger_links l "
            "JOIN chart_of_accounts a ON a.id=l.ledger_account_id ORDER BY a.account_code"
        ).fetchall()
        return [dict(row) for row in rows]

    def _prepare_manual_journal_payload(self, payload):
        """Validate and normalize a user-authored manual adjustment.

        This intentionally excludes cash receipts/payments and all journals
        generated by cheque, invoice or other operational workflows. Those
        records must be corrected from their owning module so their complete
        business chain stays consistent.
        """
        data = dict(payload or {})
        source_module = str(data.get("source_module") or "manual").strip()
        source_type = str(data.get("source_type") or "manual_adjustment").strip()
        source_id = str(data.get("source_id") or "").strip()
        if source_type == "invoice_adjustment":
            if source_module not in ("sales", "purchases") or not source_id:
                raise AccountingValidationError("برای اصلاح مرتبط با فاکتور، نوع و فاکتور معتبر را انتخاب کنید.")
            document_type = "sales_invoice" if source_module == "sales" else "purchase_invoice"
            source = self.database.connection.execute(
                "SELECT document_no_snapshot FROM accounting_source_documents WHERE document_type=? AND document_id=?",
                (document_type, source_id),
            ).fetchone()
            if not source:
                raise AccountingValidationError("فاکتور مرتبط در دفتر مالی پیدا نشد.")
            data["source_document_no_snapshot"] = str(source["document_no_snapshot"])
            normalized_lines = []
            for raw_line in data.get("lines") or ():
                line = dict(raw_line or {})
                if not line.get("source_line_id"):
                    line["source_line_id"] = source_id
                normalized_lines.append(line)
            data["lines"] = normalized_lines
        elif source_type == "party_adjustment":
            if not source_id or not self.party_service or not self.party_service.get_party(source_id):
                raise AccountingValidationError("طرف حساب مرتبط با سند پیدا نشد.")
        elif source_type == "consignment_adjustment":
            if not source_id:
                raise AccountingValidationError("برای سند مرتبط با محموله، شناسه محموله الزامی است.")
        elif source_type != "manual_adjustment":
            raise AccountingValidationError(
                "این سند از نوع عملیاتی یا خودکار است و باید از بخش ثبت‌کنندهٔ اصلی اصلاح شود."
            )
        data["source_module"] = source_module
        data["source_type"] = source_type
        data["source_id"] = source_id
        return data

    @staticmethod
    def _validate_manual_journal_header(data, actor_user_id):
        currency = str(data.get("currency_code") or "").upper()
        if currency not in CURRENCIES:
            raise AccountingValidationError("واحد پول سند حسابداری معتبر نیست.")
        if not str(data.get("jalali_date") or "").strip() or not str(data.get("description") or "").strip():
            raise AccountingValidationError("تاریخ و شرح سند حسابداری الزامی است.")
        try:
            datetime.strptime(str(data.get("gregorian_date") or ""), "%Y-%m-%d")
        except ValueError:
            raise AccountingValidationError("تاریخ میلادی سند باید با قالب سال-ماه-روز معتبر باشد.")
        if not actor_user_id:
            raise AccountingValidationError("کاربر ثبت‌کننده مشخص نیست.")
        lines = list(data.get("lines") or ())
        if len(lines) < 2:
            raise AccountingValidationError("سند باید حداقل دو ردیف داشته باشد.")
        debit = sum(AccountingService._minor(item.get("debit_minor", 0)) for item in lines)
        credit = sum(AccountingService._minor(item.get("credit_minor", 0)) for item in lines)
        if debit <= 0 or debit != credit:
            raise AccountingValidationError("جمع بدهکار و بستانکار باید برابر و بزرگ‌تر از صفر باشد.")

    def update_draft_journal(self, journal_id, payload, actor_user_id):
        """Replace a user-authored draft without changing its source identity."""
        original = self.get_journal(journal_id)
        if not original or original.get("status") != "draft":
            raise AccountingValidationError("فقط سند پیش‌نویس قابل ویرایش است.")
        data = self._prepare_manual_journal_payload(payload)
        self._validate_manual_journal_header(data, actor_user_id)
        self._assert_period_open(original.get("gregorian_date"))
        self._assert_period_open(data.get("gregorian_date"))
        identity = (original.get("source_module"), original.get("source_type"), original.get("source_id"))
        requested_identity = (data.get("source_module"), data.get("source_type"), data.get("source_id"))
        if identity != requested_identity:
            raise AccountingValidationError("مرجع اصلی پیش‌نویس در حالت ویرایش قابل تغییر نیست.")
        if str(data.get("currency_code")).upper() != original.get("currency_code"):
            raise AccountingValidationError("واحد پول پیش‌نویس پس از ایجاد قابل تغییر نیست.")
        now = _now_text()
        with self.database.transaction() as conn:
            current = conn.execute("SELECT status FROM accounting_journals WHERE id=?", (str(journal_id),)).fetchone()
            if not current or current["status"] != "draft":
                raise AccountingValidationError("وضعیت سند تغییر کرده است؛ صفحه را به‌روزرسانی کنید.")
            conn.execute(
                "UPDATE accounting_journals SET jalali_date=?,gregorian_date=?,description=?,"
                "source_document_no_snapshot=?,updated_at=?,updated_by_user_id=? WHERE id=? AND status='draft'",
                (str(data["jalali_date"]), str(data["gregorian_date"]), str(data["description"]),
                 str(data.get("source_document_no_snapshot") or original.get("source_document_no_snapshot") or ""),
                 now, str(actor_user_id), str(journal_id)),
            )
            conn.execute("DELETE FROM accounting_journal_lines WHERE journal_id=?", (str(journal_id),))
            self._insert_lines(conn, str(journal_id), original["currency_code"], list(data.get("lines") or ()))
            self._audit(conn, journal_id, "", actor_user_id, "journal.draft_updated",
                         {"journal_no": original["journal_no"], "line_count": len(data.get("lines") or ())})
        return self.get_journal(journal_id)

    def _journal_external_references(self, conn, journal_id):
        """Find operational records that depend on a journal; audit rows are retained."""
        references = []
        excluded = {"accounting_journals", "accounting_journal_lines", "accounting_audit"}
        tables = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        for table_row in tables:
            table = str(table_row[0])
            if table in excluded:
                continue
            # Table names come from sqlite_master, not external input.
            columns = conn.execute('PRAGMA table_info("{}")'.format(table.replace('"', '""'))).fetchall()
            for column_row in columns:
                column = str(column_row[1])
                if column not in ("journal_id", "accounting_journal_id", "reversal_journal_id"):
                    continue
                sql = 'SELECT COUNT(*) FROM "{}" WHERE "{}"=?'.format(
                    table.replace('"', '""'), column.replace('"', '""'))
                count = int(conn.execute(sql, (str(journal_id),)).fetchone()[0])
                if count:
                    references.append({"table": table, "column": column, "count": count})
        return references

    def delete_draft_journal(self, journal_id, actor_user_id, reason="" ):
        """Delete only an unposted, standalone manual draft; keep an audit trace."""
        original = self.get_journal(journal_id)
        if not original or original.get("status") != "draft":
            raise AccountingValidationError("فقط پیش‌نویس قابل حذف فیزیکی است؛ اسناد قطعی باید اصلاح یا خنثی شوند.")
        if original.get("source_type") not in ("manual_adjustment", "party_adjustment",
                                                "consignment_adjustment", "invoice_adjustment"):
            raise AccountingValidationError("این پیش‌نویس به یک عملیات دیگر وابسته است و از این صفحه حذف نمی‌شود.")
        if not actor_user_id:
            raise AccountingValidationError("کاربر انجام‌دهنده حذف مشخص نیست.")
        self._assert_period_open(original.get("gregorian_date"))
        with self.database.transaction() as conn:
            current = conn.execute("SELECT status FROM accounting_journals WHERE id=?", (str(journal_id),)).fetchone()
            if not current or current["status"] != "draft":
                raise AccountingValidationError("وضعیت سند تغییر کرده است؛ صفحه را به‌روزرسانی کنید.")
            references = self._journal_external_references(conn, journal_id)
            if references:
                raise AccountingValidationError(
                    "این پیش‌نویس به سوابق عملیاتی متصل است و برای جلوگیری از اختلال، حذف نمی‌شود."
                )
            self._audit(conn, journal_id, "", actor_user_id, "journal.draft_deleted", {
                "journal_no": original["journal_no"], "source_type": original["source_type"],
                "reason": str(reason or "حذف پیش‌نویس با مجوز مدیر").strip(),
                "line_count": len(original.get("lines", ())),
            })
            conn.execute("DELETE FROM accounting_journal_lines WHERE journal_id=?", (str(journal_id),))
            conn.execute("DELETE FROM accounting_journals WHERE id=? AND status='draft'", (str(journal_id),))
        return {"deleted": True, "journal_no": original["journal_no"]}

    def create_draft_journal(self, payload, actor_user_id):
        data = dict(payload or {})
        currency = str(data.get("currency_code") or "").upper()
        if currency not in CURRENCIES:
            raise AccountingValidationError("واحد پول سند حسابداری معتبر نیست.")
        jalali_date = str(data.get("jalali_date") or "").strip()
        gregorian_date = str(data.get("gregorian_date") or "").strip()
        description = str(data.get("description") or "").strip()
        if not jalali_date or not gregorian_date or not description:
            raise AccountingValidationError("تاریخ و شرح سند حسابداری الزامی است.")
        _validated_accounting_dates(jalali_date, gregorian_date)
        self._assert_period_open(gregorian_date)
        if not actor_user_id:
            raise AccountingValidationError("کاربر ثبت‌کننده مشخص نیست.")
        source_module = str(data.get("source_module") or "manual").strip()
        source_type = str(data.get("source_type") or "manual").strip()
        source_id = str(data.get("source_id") or "").strip()
        idempotency_key = str(data.get("idempotency_key") or "").strip() or None
        journal_id = _new_id()
        now = _now_text()
        lines = list(data.get("lines") or ())
        with self.database.transaction() as conn:
            if idempotency_key:
                existing = conn.execute(
                    "SELECT * FROM accounting_journals WHERE idempotency_key=?", (idempotency_key,)
                ).fetchone()
                if existing:
                    same_source = (
                        existing["source_module"] == source_module
                        and existing["source_type"] == source_type
                        and existing["source_id"] == source_id
                        and existing["currency_code"] == currency
                    )
                    if not same_source:
                        raise AccountingValidationError("کلید جلوگیری از ثبت تکراری قبلاً برای سند دیگری استفاده شده است.")
                    return self.get_journal(existing["id"])
            seq = int(conn.execute("SELECT next_number FROM accounting_sequences WHERE sequence_key='journal'").fetchone()[0])
            journal_no = "GL-{:08d}".format(seq)
            conn.execute("UPDATE accounting_sequences SET next_number=? WHERE sequence_key='journal'", (seq + 1,))
            conn.execute("""INSERT INTO accounting_journals(
                id,journal_no,jalali_date,gregorian_date,description,source_module,source_type,
                source_id,source_document_no_snapshot,currency_code,status,idempotency_key,
                reversal_of_journal_id,created_at,created_by_user_id,updated_at,updated_by_user_id)
                VALUES(?,?,?,?,?,?,?,?,?,?,'draft',?,NULL,?,?,?,?)""",
                (journal_id, journal_no, jalali_date, gregorian_date, description, source_module,
                 source_type, source_id, str(data.get("source_document_no_snapshot") or ""),
                 currency, idempotency_key, now, str(actor_user_id), now, str(actor_user_id)))
            self._insert_lines(conn, journal_id, currency, lines)
            self._audit(conn, journal_id, "", actor_user_id, "journal.draft_created",
                         {"journal_no": journal_no, "line_count": len(lines), "currency": currency})
        return self.get_journal(journal_id)

    def replace_draft_lines(self, journal_id, lines, actor_user_id):
        journal = self.get_journal(journal_id)
        if not journal or journal["status"] != "draft":
            raise AccountingValidationError("فقط سند پیش‌نویس قابل ویرایش است.")
        new_lines = list(lines or ())
        with self.database.transaction() as conn:
            conn.execute("DELETE FROM accounting_journal_lines WHERE journal_id=?", (journal_id,))
            self._insert_lines(conn, journal_id, journal["currency_code"], new_lines)
            conn.execute("UPDATE accounting_journals SET updated_at=?,updated_by_user_id=? WHERE id=?",
                         (_now_text(), str(actor_user_id), journal_id))
            self._audit(conn, journal_id, "", actor_user_id, "journal.draft_lines_replaced",
                         {"line_count": len(new_lines)})
        return self.get_journal(journal_id)

    def _insert_lines(self, conn, journal_id, currency, lines,
                      allow_inactive_accounts=False, allow_inactive_parties=False):
        for index, raw in enumerate(lines, 1):
            line = dict(raw or {})
            account_id = str(line.get("account_id") or "").strip()
            account = conn.execute("SELECT * FROM chart_of_accounts WHERE id=?", (account_id,)).fetchone()
            if (not account or (not account["is_active"] and not allow_inactive_accounts)
                    or not account["is_postable"]):
                raise AccountingValidationError("یکی از حساب‌های ردیف سند فعال یا قابل ثبت نیست.")
            debit = self._minor(line.get("debit_minor", 0))
            credit = self._minor(line.get("credit_minor", 0))
            if (debit > 0 and credit > 0) or (debit == 0 and credit == 0):
                raise AccountingValidationError("هر ردیف باید فقط یک مبلغ بدهکار یا بستانکار مثبت داشته باشد.")
            party_id = str(line.get("party_id") or "").strip()
            party_name = str(line.get("party_name_snapshot") or "").strip()
            required_role = account["required_party_role"]
            allow_any_party = bool(account["allow_any_party"])
            if (required_role or allow_any_party) and not party_id:
                raise AccountingValidationError("برای حساب تفصیلی، انتخاب شخص الزامی است.")
            if party_id:
                if not (required_role or allow_any_party):
                    raise AccountingValidationError("این حساب امکان ثبت تفصیلی شخص را ندارد.")
                if not self.party_service:
                    raise AccountingValidationError("برای اعتبارسنجی شخص تفصیلی، دفتر اشخاص در دسترس نیست.")
                party = self.party_service.get_party(party_id)
                if not party:
                    raise AccountingValidationError("شخص تفصیلی سند اصلی دیگر در دفتر اشخاص پیدا نمی‌شود.")
                if not allow_inactive_parties and (
                        not party.get("is_active") or
                        (required_role and required_role not in party.get("roles", ())) or
                        (allow_any_party and not party.get("roles"))):
                    raise AccountingValidationError("شخص انتخاب‌شده فعال نیست یا نقش لازم را ندارد.")
                party_name = str(party.get("display_name") or party_name)
                if not party_name:
                    raise AccountingValidationError("نام شخص برای نگهداری سابقه سند الزامی است.")
            conn.execute("""INSERT INTO accounting_journal_lines(
                id,journal_id,line_no,account_id,account_code_snapshot,account_name_snapshot,
                party_id,party_name_snapshot,description,debit_minor,credit_minor,
                source_line_id,consignment_id,cargo_mark_snapshot,created_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (_new_id(), journal_id, index, account_id, account["account_code"], account["account_name"],
                 party_id, party_name, str(line.get("description") or ""), debit, credit,
                 str(line.get("source_line_id") or ""), str(line.get("consignment_id") or ""),
                 str(line.get("cargo_mark_snapshot") or ""), _now_text()))

    @staticmethod
    def _minor(value):
        if isinstance(value, bool):
            raise AccountingValidationError("مبلغ سند باید عدد صحیح باشد.")
        try:
            number = int(value)
        except (TypeError, ValueError, OverflowError):
            raise AccountingValidationError("مبلغ سند باید عدد صحیح باشد.")
        if str(value).strip() not in (str(number), "+" + str(number)) and not isinstance(value, int):
            raise AccountingValidationError("مبلغ سند نباید اعشار داشته باشد.")
        if number < 0:
            raise AccountingValidationError("مبلغ سند نمی‌تواند منفی باشد.")
        if number > 9223372036854775807:
            raise AccountingValidationError("مبلغ سند از ظرفیت عددی پایگاه داده بیشتر است.")
        return number

    def _create_posted_journal_in_transaction(self, conn, payload, actor_user_id):
        """Create and post one balanced journal inside the caller's transaction."""
        data = dict(payload or {})
        currency = str(data.get("currency_code") or "").upper()
        if currency not in CURRENCIES:
            raise AccountingValidationError("واحد پول سند حسابداری معتبر نیست.")
        jalali_date = str(data.get("jalali_date") or "").strip()
        gregorian_date = str(data.get("gregorian_date") or "").strip()
        description = str(data.get("description") or "").strip()
        if not jalali_date or not gregorian_date or not description:
            raise AccountingValidationError("تاریخ و شرح سند حسابداری الزامی است.")
        try:
            datetime.strptime(gregorian_date, "%Y-%m-%d")
        except ValueError:
            raise AccountingValidationError("تاریخ میلادی سند معتبر نیست.")
        if not actor_user_id:
            raise AccountingValidationError("کاربر ثبت‌کننده مشخص نیست.")
        journal_id = _new_id()
        now = _now_text()
        seq = int(conn.execute(
            "SELECT next_number FROM accounting_sequences WHERE sequence_key='journal'").fetchone()[0])
        journal_no = "GL-{:08d}".format(seq)
        conn.execute("UPDATE accounting_sequences SET next_number=? WHERE sequence_key='journal'", (seq + 1,))
        conn.execute("""INSERT INTO accounting_journals(
            id,journal_no,jalali_date,gregorian_date,description,source_module,source_type,
            source_id,source_document_no_snapshot,currency_code,status,idempotency_key,
            reversal_of_journal_id,created_at,created_by_user_id,updated_at,updated_by_user_id)
            VALUES(?,?,?,?,?,?,?,?,?,?,'draft',?,NULL,?,?,?,?)""",
            (journal_id, journal_no, jalali_date, gregorian_date, description,
             str(data.get("source_module") or "cashbank"), str(data.get("source_type") or "financial_transaction"),
             str(data.get("source_id") or ""), str(data.get("source_document_no_snapshot") or ""),
             currency, str(data.get("idempotency_key") or "") or None,
             now, str(actor_user_id), now, str(actor_user_id)))
        lines = list(data.get("lines") or ())
        self._insert_lines(conn, journal_id, currency, lines)
        totals = conn.execute(
            "SELECT COUNT(*) AS n,COALESCE(SUM(debit_minor),0) AS d,COALESCE(SUM(credit_minor),0) AS c "
            "FROM accounting_journal_lines WHERE journal_id=?", (journal_id,)).fetchone()
        if int(totals["n"]) < 2 or int(totals["d"]) <= 0 or int(totals["d"]) != int(totals["c"]):
            raise AccountingValidationError("سند مالی باید حداقل دو ردیف و جمع بدهکار و بستانکار برابر داشته باشد.")
        conn.execute("UPDATE accounting_journals SET status='posted',posted_at=?,posted_by_user_id=?,updated_at=?,updated_by_user_id=? WHERE id=?",
                     (now, str(actor_user_id), now, str(actor_user_id), journal_id))
        self._audit(conn, journal_id, "", actor_user_id, "journal.posted",
                    {"journal_no": journal_no, "debit_minor": int(totals["d"]),
                     "credit_minor": int(totals["c"]), "line_count": int(totals["n"])})
        return journal_id, journal_no

    def _owner_accounting_date(self, source_gregorian="", source_jalali="", use_today=False):
        """Return a validated posting date pair for owner subledger sync."""
        if not use_today:
            gregorian = str(source_gregorian or "")[:10]
            jalali = str(source_jalali or "")
            try:
                datetime.strptime(gregorian, "%Y-%m-%d")
                if jalali:
                    return jalali, gregorian
            except ValueError:
                pass
        today = date.today()
        try:
            from rasme_kasebi_persian.core.jalali import format_jalali
            jalali = format_jalali(today, persian_digits=False)
        except Exception:
            jalali = today.strftime("%Y/%m/%d")
        return jalali, today.isoformat()

    def _sync_owner_source_amount(self, sync_kind, source_id, party_id, party_name,
                                  consignment_id, consignment_no, currency,
                                  target_amount_minor, jalali_date, gregorian_date,
                                  description, actor_user_id, cost_source_type=None,
                                  cost_title=None, existing_state=_OWNER_SYNC_UNLOADED):
        """Post only the difference between an operational owner amount and its ledger copy."""
        source_id = str(source_id or "").strip()
        party_id = str(party_id or "").strip()
        currency = str(currency or "").upper()
        if not source_id or not party_id or currency not in CURRENCIES:
            return False
        target_amount = int(target_amount_minor or 0)
        if existing_state is _OWNER_SYNC_UNLOADED:
            existing = self.database.connection.execute(
                "SELECT * FROM accounting_owner_sync_state WHERE sync_kind=? AND source_id=?",
                (str(sync_kind), source_id),
            ).fetchone()
        else:
            # None is a meaningful cached answer: no row existed when the caller's
            # single batch query ran. Do not silently fall back to a per-item query.
            existing = existing_state
        previous_amount = int(existing["posted_amount_minor"] or 0) if existing else 0
        previous_party = str(existing["party_id"] or "") if existing else party_id
        previous_currency = str(existing["currency_code"] or currency) if existing else currency
        previous_revision = int(existing["revision_no"] or 0) if existing else 0
        if previous_party != party_id or previous_currency != currency:
            # Confirmed source records are expected to be immutable. Refuse an
            # ownership/currency rewrite instead of silently moving old debt.
            raise AccountingValidationError("مالک یا واحد پول یک سهم ثبت‌شده تغییر کرده است؛ ابتدا باید اصلاحیه حسابداری ثبت شود.")
        delta = target_amount - previous_amount
        if delta == 0:
            if existing:
                return False
            with self.database.transaction() as conn:
                conn.execute("""INSERT INTO accounting_owner_sync_state(
                    sync_kind,source_id,party_id,party_name_snapshot,consignment_id,
                    consignment_no_snapshot,currency_code,posted_amount_minor,revision_no,
                    document_date,jalali_date,updated_at)
                    VALUES(?,?,?,?,?,?,?,0,0,?,?,?)""",
                    (sync_kind, source_id, party_id, str(party_name or ""),
                     str(consignment_id or ""), str(consignment_no or ""), currency,
                     str(gregorian_date or ""), str(jalali_date or ""), _now_text()))
            return False

        revision = previous_revision + 1
        if previous_amount != 0:
            # A later change is posted on the date it is detected so historical
            # statements are not silently rewritten.
            post_jalali, post_gregorian = self._owner_accounting_date(use_today=True)
        else:
            post_jalali, post_gregorian = self._owner_accounting_date(
                gregorian_date, jalali_date, use_today=False)
        abs_delta = abs(delta)
        lines = []
        if delta > 0:
            lines.extend([
                {"account_id": "system-account-2500", "debit_minor": abs_delta,
                 "description": description, "source_line_id": source_id,
                 "consignment_id": str(consignment_id or "")},
                {"account_id": "system-account-2200", "credit_minor": abs_delta,
                 "party_id": party_id, "party_name_snapshot": str(party_name or ""),
                 "description": description, "source_line_id": source_id,
                 "consignment_id": str(consignment_id or "")},
            ])
        else:
            lines.extend([
                {"account_id": "system-account-2200", "debit_minor": abs_delta,
                 "party_id": party_id, "party_name_snapshot": str(party_name or ""),
                 "description": description, "source_line_id": source_id,
                 "consignment_id": str(consignment_id or "")},
                {"account_id": "system-account-2500", "credit_minor": abs_delta,
                 "description": description, "source_line_id": source_id,
                 "consignment_id": str(consignment_id or "")},
            ])
        journal_payload = {
            "jalali_date": post_jalali, "gregorian_date": post_gregorian,
            "description": description,
            "source_module": "consignments" if sync_kind == "consignment_transport" else "sales",
            "source_type": "owner_{}".format(sync_kind),
            "source_id": source_id,
            "source_document_no_snapshot": str(consignment_no or ""),
            "currency_code": currency,
            "idempotency_key": "owner-sync:{}:{}:{}".format(sync_kind, source_id, revision),
            "lines": lines,
        }
        with self.database.transaction() as conn:
            journal_id, _journal_no = self._create_posted_journal_in_transaction(
                conn, journal_payload, actor_user_id)
            now = _now_text()
            conn.execute("""INSERT INTO accounting_owner_sync_state(
                sync_kind,source_id,party_id,party_name_snapshot,consignment_id,
                consignment_no_snapshot,currency_code,posted_amount_minor,revision_no,
                document_date,jalali_date,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(sync_kind,source_id) DO UPDATE SET
                    party_name_snapshot=excluded.party_name_snapshot,
                    consignment_id=excluded.consignment_id,
                    consignment_no_snapshot=excluded.consignment_no_snapshot,
                    posted_amount_minor=excluded.posted_amount_minor,
                    revision_no=excluded.revision_no,
                    document_date=excluded.document_date,
                    jalali_date=excluded.jalali_date,
                    updated_at=excluded.updated_at""",
                (sync_kind, source_id, party_id, str(party_name or ""),
                 str(consignment_id or ""), str(consignment_no or ""), currency,
                 target_amount, revision, str(post_gregorian), str(post_jalali), now))
            if cost_source_type:
                conn.execute("""INSERT INTO accounting_owner_cost_deductions(
                    id,source_type,source_id,revision_no,party_id,party_name_snapshot,
                    consignment_id,consignment_no_snapshot,title_snapshot,amount_minor,
                    currency_code,document_date,jalali_date,journal_id,transaction_id,
                    created_at,created_by_user_id)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL,?,?)""",
                    (_new_id(), cost_source_type, source_id, revision, party_id,
                     str(party_name or ""), str(consignment_id or ""),
                     str(consignment_no or ""), str(cost_title or description), -delta,
                     currency, str(post_gregorian), str(post_jalali), journal_id,
                     now, str(actor_user_id)))
        return True

    def _sync_owner_commissions(self, sales_service, actor_user_id, consignment_service=None):
        list_entries = getattr(sales_service, "list_owner_commission_entries", None)
        if not callable(list_entries):
            return 0
        changed = 0
        entries = [dict(row) for row in (list_entries() or ())]
        existing_state_by_source = {
            str(row["source_id"]): row for row in self.database.connection.execute(
                "SELECT * FROM accounting_owner_sync_state WHERE sync_kind='commission'"
            ).fetchall()
        }
        status_by_consignment = {}
        if consignment_service is not None:
            status_reader = getattr(consignment_service, "list_status_by_ids", None)
            if callable(status_reader):
                ids = {str(row.get("consignment_id_snapshot") or "") for row in entries
                       if str(row.get("consignment_id_snapshot") or "")}
                try:
                    status_by_consignment = dict(status_reader(ids) or {})
                except Exception:
                    status_by_consignment = {}
        for entry in entries:
            entry = dict(entry)
            # Commission entries are created from confirmed sales. Zero values
            # are still remembered so repeated dashboard syncs stay idempotent.
            desired = int(entry.get("net_owner_payable_minor", entry.get("owner_payable_minor", 0)) or 0)
            consignment_id = str(entry.get("consignment_id_snapshot") or "")
            if consignment_id and consignment_service is not None:
                source_status = status_by_consignment.get(consignment_id)
                if source_status is None:
                    # Compatibility for older service adapters; the production
                    # ConsignmentService uses the batched status map above.
                    try:
                        source_waybill = consignment_service.get(consignment_id)
                    except Exception:
                        source_waybill = None
                    source_status = str((source_waybill or {}).get("status") or "")
                if str(source_status or "").strip() in (
                        "لغوشده", "لغو شده", "ابطال‌شده", "ابطال شده", "باطل", "cancelled", "canceled", "void"):
                    desired = 0
            owner_id = str(entry.get("owner_party_id") or "")
            if not owner_id:
                continue
            invoice_no = str(entry.get("invoice_no_snapshot") or "")
            consignment_no = str(entry.get("source_document_no_snapshot") or "")
            description = "ثبت سهم قطعی صاحب بار بابت فاکتور {} / بارنامه {}".format(
                invoice_no or "—", consignment_no or "—")
            changed += int(self._sync_owner_source_amount(
                "commission", entry.get("id"), owner_id,
                entry.get("owner_name_snapshot") or "", consignment_id,
                consignment_no, entry.get("currency") or "IRT", desired,
                entry.get("invoice_jalali_date") or "", entry.get("invoice_gregorian_date") or "",
                description, actor_user_id,
                existing_state=existing_state_by_source.get(str(entry.get("id") or ""))))
        return changed

    def _sync_owner_consignment_costs(self, consignment_service, sales_service,
                                      base_currency, actor_user_id):
        if consignment_service is None:
            return 0
        list_method = getattr(consignment_service, "list", None)
        get_method = getattr(consignment_service, "get", None)
        if not callable(list_method) or not callable(get_method):
            return 0
        currency_by_consignment = {}
        if sales_service is not None:
            commission_list = getattr(sales_service, "list_owner_commission_entries", None)
            if callable(commission_list):
                for row in commission_list() or ():
                    consignment_id = str(row.get("consignment_id_snapshot") or "")
                    currency = str(row.get("currency") or "").upper()
                    if consignment_id and currency in CURRENCIES:
                        currency_by_consignment.setdefault(consignment_id, currency)
        fallback_currency = str(base_currency or "IRT").upper()
        if fallback_currency not in CURRENCIES:
            fallback_currency = "IRT"

        desired_sources = {}
        bulk_reader = getattr(consignment_service, "list_accounting_sync_documents", None)
        if callable(bulk_reader):
            headers = bulk_reader() or ()
        else:
            try:
                headers = list_method(status="همه") or ()
            except TypeError:
                headers = list_method() or ()
        for header in headers:
            consignment_id = str(header.get("id") or "")
            if not consignment_id:
                continue
            # Batch readers already include freight rows and intentionally omit
            # product-line details; older adapters continue to use get().
            full = header if isinstance(header.get("transport_costs"), (list, tuple)) else (get_method(consignment_id) or header)
            owner_id = str(full.get("owner_party_id") or "")
            if not owner_id:
                continue
            active = str(full.get("status") or "").strip() == "تأییدشده"
            currency = currency_by_consignment.get(consignment_id, fallback_currency)
            for cost in (full.get("transport_costs") or ()):
                cost = dict(cost)
                cost_id = str(cost.get("id") or "")
                if not cost_id:
                    continue
                # A waybill contains the allocation policy/estimate, not proof
                # that a cash expense has actually been posted. Never book a
                # payable/clearing movement here: the actual payment voucher's
                # owner_cost_deduction is the single accounting event that reduces
                # account 2200 and offsets the owner's share of the expense.
                # Setting desired to zero also reverses legacy double postings
                # created by older builds; the immutable reversal stays auditable.
                desired = 0
                title = "هزینه حمل" + (" - {}".format(str(cost.get("notes") or "").strip())
                                      if str(cost.get("notes") or "").strip() else "")
                desired_sources[cost_id] = {
                    "party_id": owner_id,
                    "party_name": str(full.get("owner_name_snapshot") or ""),
                    "consignment_id": consignment_id,
                    "consignment_no": str(full.get("document_no") or ""),
                    "currency": currency,
                    "desired": desired,
                    "gregorian_date": str(full.get("gregorian_date") or ""),
                    "jalali_date": str(full.get("jalali_date") or ""),
                    "title": title,
                }

        prior_sources = self.database.connection.execute(
            "SELECT * FROM accounting_owner_sync_state WHERE sync_kind='consignment_transport'"
        ).fetchall()
        existing_state_by_source = {str(row["source_id"]): row for row in prior_sources}
        # A removed/cancelled cost is synchronized to zero, producing an
        # explicit reversing journal while retaining its immutable history.
        for previous in prior_sources:
            cost_id = str(previous["source_id"])
            desired_sources.setdefault(cost_id, {
                "party_id": str(previous["party_id"]),
                "party_name": str(previous["party_name_snapshot"] or ""),
                "consignment_id": str(previous["consignment_id"] or ""),
                "consignment_no": str(previous["consignment_no_snapshot"] or ""),
                "currency": str(previous["currency_code"]),
                "desired": 0,
                "gregorian_date": str(previous["document_date"] or ""),
                "jalali_date": str(previous["jalali_date"] or ""),
                "title": "برگشت هزینه حمل ثبت‌شده",
            })
        changed = 0
        for cost_id, item in desired_sources.items():
            description = "کسر هزینه بر عهده صاحب بار بابت بارنامه {} - {}".format(
                item["consignment_no"] or "—", item["title"])
            changed += int(self._sync_owner_source_amount(
                "consignment_transport", cost_id, item["party_id"], item["party_name"],
                item["consignment_id"], item["consignment_no"], item["currency"],
                -int(item["desired"]), item["jalali_date"], item["gregorian_date"],
                description, actor_user_id, cost_source_type="consignment_transport",
                cost_title=item["title"], existing_state=existing_state_by_source.get(str(cost_id))))
        return changed

    def get_owner_cost_deduction_totals(self, party_id, currency, as_of_date=None):
        """Return owner-borne costs paid by the shop, grouped by consignment."""
        rows = self.database.connection.execute(
            """SELECT d.*,j.journal_no,j.gregorian_date AS posting_date,
                      j.jalali_date AS posting_jalali_date
               FROM accounting_owner_cost_deductions d
               JOIN accounting_journals j ON j.id=d.journal_id
               WHERE d.party_id=? AND d.currency_code=? AND j.status='posted'
                 AND (? IS NULL OR j.gregorian_date<=?)
               ORDER BY j.gregorian_date,j.created_at,j.journal_no,d.id""",
            (str(party_id or ""), str(currency or "").upper(), as_of_date, as_of_date),
        ).fetchall()
        by_consignment = {}
        total = 0
        details = []
        for row in rows:
            item = dict(row)
            amount = int(item.get("amount_minor") or 0)
            key = str(item.get("consignment_id") or "")
            by_consignment[key] = by_consignment.get(key, 0) + amount
            total += amount
            details.append(item)
        return {"total_minor": total, "by_consignment": by_consignment, "details": details}

    @staticmethod
    def _allocate_amount_by_quantity(amount_minor, allocations):
        """Split an integer amount over source quantities without losing a minor unit."""
        amount = int(amount_minor or 0)
        rows = [dict(item or {}) for item in (allocations or ())]
        quantities = []
        total_qty = Decimal("0")
        for item in rows:
            try:
                qty = Decimal(str(item.get("base_quantity") or "0"))
            except Exception:
                return None
            if not qty.is_finite() or qty <= 0:
                return None
            quantities.append(qty)
            total_qty += qty
        if not rows or total_qty <= 0:
            return None
        result = []
        remaining = amount
        for index, (item, qty) in enumerate(zip(rows, quantities)):
            if index == len(rows) - 1:
                part = remaining
            else:
                part = int((Decimal(amount) * qty / total_qty).quantize(
                    Decimal("1"), rounding=ROUND_HALF_UP))
                remaining -= part
            result.append((item, part))
        return result

    def _build_sales_classification_targets(self, sales_service, invoice,
                                           owner_entries_override=None,
                                           return_headers_override=None):
        """Calculate the net income/VAT components from immutable invoice/return snapshots.

        The clearing account is only released when its residual is fully explained by
        owned-stock sales, the shop's consignment margin, customer freight, and VAT.
        Legacy or incomplete source snapshots are left in clearing rather than guessed.
        """
        get_invoice = getattr(sales_service, "get_invoice", None)
        list_entries = getattr(sales_service, "list_owner_commission_entries", None)
        if not callable(get_invoice) or not callable(list_entries):
            return None
        detail = get_invoice(invoice.get("id"))
        if not detail:
            return None
        lines = list(detail.get("lines") or ())
        if not lines:
            return None

        source_entries = (owner_entries_override if owner_entries_override is not None else (list_entries() or ()))
        owner_entries = [dict(row) for row in source_entries
                         if str(row.get("invoice_id") or "") == str(invoice.get("id") or "")]
        consignment_source_ids = {str(row.get("source_id") or "") for row in owner_entries}
        store_sales = 0
        consignment_sales = 0
        original_line_allocations = {}
        for line in lines:
            line_id = str(line.get("id") or "")
            allocations = list(line.get("allocations") or ())
            original_line_allocations[line_id] = allocations
            if not allocations:
                # A legacy line with an owner commission entry is consignment;
                # otherwise retain its amount as store-owned sales only if the
                # invoice has no owner-source ambiguity.
                if any(str(row.get("invoice_line_id") or "") == line_id for row in owner_entries):
                    return None
                store_sales += int(line.get("net_tax_basis_minor") or 0)
                continue
            split = self._allocate_amount_by_quantity(
                int(line.get("net_tax_basis_minor") or 0), allocations)
            if split is None:
                return None
            for allocation, part in split:
                source_type = str(allocation.get("source_type_snapshot") or "")
                source_id = str(allocation.get("source_id") or "")
                if source_type == "امانی" or source_id in consignment_source_ids:
                    consignment_sales += part
                elif source_type == "خرید":
                    store_sales += part
                else:
                    # Do not classify unknown source types into revenue.
                    return None

        returned_store = 0
        returned_consignment = 0
        returned_vat = 0
        list_returns = getattr(sales_service, "list_returns", None)
        get_return = getattr(sales_service, "get_return", None)
        if return_headers_override is not None:
            return_headers = [dict(row or {}) for row in return_headers_override]
        elif callable(list_returns):
            return_headers = [dict(row or {}) for row in (list_returns() or ())]
        else:
            return_headers = []
        if return_headers:
            for ret_header in return_headers:
                if str(ret_header.get("sales_invoice_id") or "") != str(invoice.get("id") or ""):
                    continue
                returned_vat += int(ret_header.get("vat_credit_minor") or 0)
                ret_detail = get_return(ret_header.get("id")) if callable(get_return) else ret_header
                for ret_line in (ret_detail or {}).get("lines", ()):
                    allocations = list(ret_line.get("allocations") or ())
                    if not allocations:
                        allocations = original_line_allocations.get(str(ret_line.get("sales_line_id") or ""), [])
                    split = self._allocate_amount_by_quantity(
                        int(ret_line.get("net_credit_minor") or 0), allocations)
                    if split is None:
                        return None
                    original_types = original_line_allocations.get(str(ret_line.get("sales_line_id") or ""), [])
                    type_by_source = {str(a.get("source_id") or ""): str(a.get("source_type_snapshot") or "")
                                      for a in original_types}
                    for allocation, part in split:
                        source_type = str(allocation.get("source_type_snapshot") or
                                          type_by_source.get(str(allocation.get("source_id") or ""), ""))
                        if source_type == "امانی" or str(allocation.get("source_id") or "") in consignment_source_ids:
                            returned_consignment += part
                        elif source_type == "خرید":
                            returned_store += part
                        else:
                            return None

        store_sales -= returned_store
        consignment_sales -= returned_consignment
        owner_payable = sum(int(row.get("net_owner_payable_minor", row.get("owner_payable_minor", 0)) or 0)
                            for row in owner_entries)
        consignment_ids = sorted({str(row.get("consignment_id_snapshot") or "").strip()
                                  for row in owner_entries if str(row.get("consignment_id_snapshot") or "").strip()})
        # An owner-borne transport allocation is not shop revenue. Do not release
        # the related consignment commission while its linked cash-expense voucher
        # is still missing: the cash expense deduction is the evidence that the
        # owner cost has actually been settled in the shop ledger.
        if consignment_ids:
            marks = ",".join("?" for _ in consignment_ids)
            transport_rows = self.database.connection.execute(
                """SELECT consignment_id,currency_code,SUM(ABS(posted_amount_minor)) AS amount_minor
                   FROM accounting_owner_sync_state
                   WHERE sync_kind='consignment_transport' AND consignment_id IN ({})
                     AND currency_code=?
                   GROUP BY consignment_id,currency_code""".format(marks),
                tuple(consignment_ids) + (str(invoice.get("base_currency") or "IRT").upper(),),
            ).fetchall()
            for transport in transport_rows:
                expected_cost = int(transport["amount_minor"] or 0)
                if expected_cost <= 0:
                    continue
                matched = self.database.connection.execute(
                    """SELECT COALESCE(SUM(ABS(d.amount_minor)),0) AS amount_minor
                       FROM accounting_owner_cost_deductions d
                       JOIN accounting_journals j ON j.id=d.journal_id AND j.status='posted'
                       JOIN cash_transactions t ON t.id=d.transaction_id AND t.status='posted'
                       WHERE d.source_type='cash_expense' AND d.consignment_id=? AND d.currency_code=?""",
                    (str(transport["consignment_id"] or ""), str(transport["currency_code"] or "").upper()),
                ).fetchone()
                if int(matched["amount_minor"] or 0) < expected_cost:
                    return None
        commission_revenue = consignment_sales - owner_payable
        freight = int(detail.get("freight_minor", invoice.get("freight_minor", 0)) or 0)
        output_vat = int(detail.get("output_vat_minor", detail.get("vat_amount_minor", 0)) or 0) - returned_vat
        if min(store_sales, freight, output_vat) < 0:
            return None

        # Reconcile with the exact clearing remainder before releasing any balance.
        expected_residual = (int(invoice.get("final_amount_minor") or 0)
                             - sum(int(row.get("customer_credit_minor") or 0)
                                   for row in return_headers
                                   if str(row.get("sales_invoice_id") or "") == str(invoice.get("id") or ""))
                             - owner_payable)
        explained_residual = store_sales + commission_revenue + freight + output_vat
        if explained_residual != expected_residual:
            return None
        return {
            "store_sales_minor": int(store_sales),
            "commission_revenue_minor": int(commission_revenue),
            "customer_freight_minor": int(freight),
            "output_vat_minor": int(output_vat),
        }

    def _sync_sales_revenue_classification(self, sales_service, actor_user_id):
        """Move only the explained residual from sales clearing into revenue and VAT."""
        changed = 0
        invoices = [dict(row) for row in (sales_service.list_invoices(status="تأییدشده") or ())]
        all_owner_entries = [dict(row) for row in (sales_service.list_owner_commission_entries() or ())]
        entries_by_invoice = {}
        for entry in all_owner_entries:
            entries_by_invoice.setdefault(str(entry.get("invoice_id") or ""), []).append(entry)
        list_returns = getattr(sales_service, "list_returns", None)
        all_returns = [dict(row) for row in (list_returns() or ())] if callable(list_returns) else []
        returns_by_invoice = {}
        for ret in all_returns:
            returns_by_invoice.setdefault(str(ret.get("sales_invoice_id") or ""), []).append(ret)
        for invoice in invoices:
            invoice_id = str(invoice.get("id") or "").strip()
            currency = str(invoice.get("base_currency") or "").upper()
            if not invoice_id or currency not in CURRENCIES:
                continue
            targets = self._build_sales_classification_targets(
                sales_service, invoice, entries_by_invoice.get(invoice_id, ()),
                returns_by_invoice.get(invoice_id, ()))
            if targets is None:
                continue
            previous = self.database.connection.execute(
                "SELECT * FROM accounting_sales_classification_state WHERE invoice_id=?",
                (invoice_id,),
            ).fetchone()
            if previous and str(previous["currency_code"]) != currency:
                raise AccountingValidationError("واحد پول طبقه‌بندی درآمد فاکتور تغییر کرده است؛ اصلاح دستی دفترکل لازم است.")
            old = {
                "store_sales_minor": int(previous["store_sales_minor"] or 0) if previous else 0,
                "commission_revenue_minor": int(previous["commission_revenue_minor"] or 0) if previous else 0,
                "customer_freight_minor": int(previous["customer_freight_minor"] or 0) if previous else 0,
                "output_vat_minor": int(previous["output_vat_minor"] or 0) if previous else 0,
            }
            deltas = {key: int(value) - old[key] for key, value in targets.items()}
            if not any(deltas.values()):
                continue
            account_map = {
                "store_sales_minor": "system-account-4210",
                "commission_revenue_minor": "system-account-4100",
                "customer_freight_minor": "system-account-4220",
                "output_vat_minor": "system-account-2410",
            }
            journal_lines = []
            for key, delta in deltas.items():
                if not delta:
                    continue
                line = {"account_id": account_map[key], "description": {
                    "store_sales_minor": "درآمد فروش موجودی متعلق به فروشگاه",
                    "commission_revenue_minor": "درآمد خالص حق‌العمل و سهم فروشگاه از بار امانی",
                    "customer_freight_minor": "هزینه حمل دریافت‌شده از مشتری",
                    "output_vat_minor": "مالیات بر ارزش افزوده فروش",
                }[key]}
                if delta > 0:
                    line["credit_minor"] = delta
                else:
                    line["debit_minor"] = -delta
                journal_lines.append(line)
            clearing_delta = sum(deltas.values())
            if clearing_delta > 0:
                journal_lines.append({"account_id": "system-account-2500", "debit_minor": clearing_delta,
                                      "description": "تسویه مانده فروش قطعی از حساب واسط"})
            elif clearing_delta < 0:
                journal_lines.append({"account_id": "system-account-2500", "credit_minor": -clearing_delta,
                                      "description": "بازگشت اصلاحیه به حساب واسط فروش قطعی"})
            revision = (int(previous["revision_no"] or 0) if previous else 0) + 1
            key = "sales:classification:{}:{}".format(invoice_id, revision)
            with self.database.transaction() as conn:
                journal_id, _journal_no = self._create_posted_journal_in_transaction(conn, {
                    "jalali_date": invoice.get("jalali_date") or "",
                    "gregorian_date": invoice.get("gregorian_date") or "",
                    "description": "تفکیک درآمد، حق‌العمل و مالیات فاکتور فروش {}".format(invoice.get("document_no") or ""),
                    "source_module": "sales", "source_type": "sales_revenue_classification",
                    "source_id": invoice_id, "source_document_no_snapshot": invoice.get("document_no") or "",
                    "currency_code": currency, "idempotency_key": key,
                    "lines": journal_lines,
                }, actor_user_id)
                conn.execute("""INSERT INTO accounting_sales_classification_state(
                    invoice_id,currency_code,store_sales_minor,commission_revenue_minor,
                    customer_freight_minor,output_vat_minor,last_journal_id,revision_no,updated_at)
                    VALUES(?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(invoice_id) DO UPDATE SET
                    store_sales_minor=excluded.store_sales_minor,
                    commission_revenue_minor=excluded.commission_revenue_minor,
                    customer_freight_minor=excluded.customer_freight_minor,
                    output_vat_minor=excluded.output_vat_minor,
                    last_journal_id=excluded.last_journal_id,
                    revision_no=excluded.revision_no,updated_at=excluded.updated_at""",
                    (invoice_id, currency, targets["store_sales_minor"], targets["commission_revenue_minor"],
                     targets["customer_freight_minor"], targets["output_vat_minor"], journal_id,
                     revision, _now_text()))
            changed += 1
        return changed

    @staticmethod
    def _purchase_return_variance_minor(inventory_value_ex_tax_minor, supplier_credit_net_minor):
        """Positive means inventory carrying cost exceeds the supplier's net credit."""
        return int(inventory_value_ex_tax_minor or 0) - int(supplier_credit_net_minor or 0)

    def _sync_inventory_valuation_journals(self, sales_service=None, purchase_service=None, actor_user_id="system"):
        """Post pending immutable valuation, correction, and reversal events exactly once."""
        inventory_service = getattr(self, "inventory_valuation_service", None)
        inventory_db = getattr(inventory_service, "database", None) if inventory_service is not None else None
        if inventory_db is None:
            return 0

        supported_events = (
            "خرید", "فروش", "برگشت فروش", "برگشت خرید", "مصرف نمونه", "حواله خروج",
            "تعدیل مثبت", "تعدیل منفی", "ورود تعدیلی", "ضایعات", "ثبت ضایعات",
            "تکمیل بهای لایهٔ موجودی قدیمی", "اصلاح ارزش‌گذاری موجودی قدیمی",
            "برگشت ارزش‌گذاری در اصلاح فاکتور فروش", "برگشت ارزش‌گذاری در حذف فاکتور خرید",
            "ضایعات برگشت فروش", "برگشت ارزش‌گذاری در حذف زنجیره برگشت فروش",
        )
        placeholders = ",".join("?" for _ in supported_events)
        rows = inventory_db.connection.execute(
            "SELECT * FROM inventory_valuation_ledger WHERE event_type IN ({}) "
            "AND product_id<>'' ORDER BY occurred_at,id".format(placeholders),
            supported_events,
        ).fetchall()
        if not rows:
            return 0

        existing_keys = {
            str(row[0]) for row in self.database.connection.execute(
                "SELECT idempotency_key FROM accounting_journals "
                "WHERE idempotency_key LIKE 'inventory-valuation:%'"
            ).fetchall()
        }
        reversal_event_types = {
            "برگشت ارزش‌گذاری در اصلاح فاکتور فروش",
            "برگشت ارزش‌گذاری در حذف فاکتور خرید",
            "برگشت ارزش‌گذاری در حذف زنجیره برگشت فروش",
        }
        pending = []
        for row in rows:
            event_type = str(row["event_type"] or "")
            event_key = str(row["event_key"] or "")
            key = "inventory-valuation:{}".format(event_key)
            if key in existing_keys:
                continue
            try:
                details = json.loads(row["details_json"] or "{}")
            except (TypeError, ValueError):
                details = {}

            if event_type in reversal_event_types:
                original_event_key = str(details.get("reverses_valuation_event_key") or "").strip()
                if not original_event_key:
                    continue
                original_key = "inventory-valuation:{}".format(original_event_key)
                original = self.database.connection.execute(
                    "SELECT id,status FROM accounting_journals WHERE idempotency_key=? LIMIT 1",
                    (original_key,),
                ).fetchone()
                # A physical correction may precede the first GL sync. In that case
                # there is no posted valuation to reverse; never create an orphan GL entry.
                if not original or str(original["status"] or "") != "posted":
                    continue
                already_reversed = self.database.connection.execute(
                    "SELECT 1 FROM accounting_journals WHERE reversal_of_journal_id=? LIMIT 1",
                    (str(original["id"]),),
                ).fetchone()
                if already_reversed:
                    continue
                pending.append((row, key, details))
                continue

            primary_missing = abs(int(row["value_delta_minor"] or 0)) > 0
            variance_key = key + ":price-variance"
            variance_missing = (
                event_type == "برگشت خرید"
                and "supplier_credit_net_minor" in details
                and int(details.get("supplier_credit_net_minor") or 0) >= 0
                and variance_key not in existing_keys
            )
            if primary_missing or variance_missing:
                pending.append((row, key, details))

        if not pending:
            return 0

        purchase_line_ids = set()
        sales_line_ids = set()
        purchase_document_ids = set()
        for row, _key, details in pending:
            event_type = str(row["event_type"] or "")
            if event_type == "خرید" and details.get("purchase_line_id"):
                purchase_line_ids.add(str(details["purchase_line_id"]))
            elif event_type in ("فروش", "برگشت فروش", "ضایعات برگشت فروش") and details.get("sales_line_id"):
                sales_line_ids.add(str(details["sales_line_id"]))
            if event_type not in reversal_event_types:
                source = inventory_db.connection.execute(
                    "SELECT source_document_id,source_type FROM inventory_sources WHERE id=?",
                    (str(row["source_id"] or ""),),
                ).fetchone()
                if source and str(source["source_type"] or "") == "خرید" and source["source_document_id"]:
                    purchase_document_ids.add(str(source["source_document_id"]))

        purchase_invoices = {}
        sales_invoices = {}

        def load_invoice(service, invoice_id, target):
            if service is None or not invoice_id or invoice_id in target:
                return
            getter = getattr(service, "get_invoice", None)
            if callable(getter):
                try:
                    invoice = getter(invoice_id)
                except Exception:
                    invoice = None
                if invoice:
                    invoice_data = dict(invoice)
                    if invoice_data.get("is_deleted") or str(invoice_data.get("status") or "") in ("لغوشده", "حذف‌شده"):
                        return
                    target[str(invoice_id)] = invoice_data

        for invoice_id in purchase_document_ids:
            load_invoice(purchase_service, invoice_id, purchase_invoices)

        def build_line_map(service, wanted_line_ids, table_name, target_invoices):
            """Resolve only referenced source lines; support gated and lightweight adapters."""
            result = {}
            wanted = {str(value) for value in wanted_line_ids if str(value)}
            if service is None or not wanted:
                return result
            service_db = getattr(service, "database", None)
            connection = getattr(service_db, "connection", None)
            invoice_ids = set()
            if connection is not None:
                marks = ",".join("?" for _ in wanted)
                try:
                    rows_found = connection.execute(
                        "SELECT DISTINCT invoice_id FROM {} WHERE id IN ({})".format(table_name, marks),
                        tuple(sorted(wanted)),
                    ).fetchall()
                    invoice_ids.update(str(item[0]) for item in rows_found if item[0])
                except Exception:
                    invoice_ids.clear()
            if invoice_ids:
                for invoice_id in invoice_ids:
                    load_invoice(service, invoice_id, target_invoices)
            else:
                # Test adapters and some read-only service wrappers intentionally
                # expose invoices without exposing their private database handle.
                list_method = getattr(service, "list_invoices", None)
                if callable(list_method):
                    try:
                        headers = list_method(status="تأییدشده") or ()
                    except TypeError:
                        headers = list_method() or ()
                    for header in headers:
                        invoice_id = str((header or {}).get("id") or "")
                        load_invoice(service, invoice_id, target_invoices)
            for invoice_id, invoice in target_invoices.items():
                for line in invoice.get("lines", ()) or ():
                    line_id = str(line.get("id") or "")
                    if line_id in wanted:
                        result[line_id] = (invoice, dict(line))
            return result

        purchase_line_map = build_line_map(
            purchase_service, purchase_line_ids, "purchase_invoice_lines", purchase_invoices,
        )
        sales_line_map = build_line_map(
            sales_service, sales_line_ids, "sales_invoice_lines", sales_invoices,
        )

        def apply_return_date(invoice, service, return_document_no):
            if not return_document_no or service is None:
                return invoice
            connection = getattr(getattr(service, "database", None), "connection", None)
            table = "sales_returns" if service is sales_service else "purchase_returns"
            if connection is not None:
                try:
                    returned = connection.execute(
                        "SELECT jalali_date,gregorian_date FROM {} WHERE document_no=?".format(table),
                        (str(return_document_no),),
                    ).fetchone()
                    if returned:
                        updated = dict(invoice)
                        updated["jalali_date"] = returned["jalali_date"]
                        updated["gregorian_date"] = returned["gregorian_date"]
                        return updated
                except Exception:
                    pass
            list_method = getattr(service, "list_returns", None)
            get_method = getattr(service, "get_return", None)
            if callable(list_method):
                try:
                    for header in list_method() or ():
                        if str(header.get("document_no") or "") != str(return_document_no):
                            continue
                        returned = get_method(header.get("id")) if callable(get_method) else header
                        if returned:
                            updated = dict(invoice)
                            updated["jalali_date"] = returned.get("jalali_date") or updated.get("jalali_date")
                            updated["gregorian_date"] = returned.get("gregorian_date") or updated.get("gregorian_date")
                            return updated
                except Exception:
                    pass
            return invoice

        posted = 0
        for row, key, details in pending:
            event_type = str(row["event_type"] or "")
            value_delta = int(row["value_delta_minor"] or 0)
            amount = abs(value_delta)

            if event_type in reversal_event_types:
                original_event_key = str(details.get("reverses_valuation_event_key") or "").strip()
                original_key = "inventory-valuation:{}".format(original_event_key)
                original_row = self.database.connection.execute(
                    "SELECT id,status,currency_code FROM accounting_journals WHERE idempotency_key=? LIMIT 1",
                    (original_key,),
                ).fetchone()
                if not original_row or str(original_row["status"] or "") != "posted":
                    continue
                already_reversed = self.database.connection.execute(
                    "SELECT 1 FROM accounting_journals WHERE reversal_of_journal_id=? LIMIT 1",
                    (str(original_row["id"]),),
                ).fetchone()
                if already_reversed:
                    continue
                original = self.get_journal(str(original_row["id"]))
                if not original or not original.get("lines"):
                    continue
                inverse_lines = []
                for original_line in original["lines"]:
                    line = dict(original_line)
                    line.pop("id", None)
                    line["debit_minor"] = int(original_line.get("credit_minor") or 0)
                    line["credit_minor"] = int(original_line.get("debit_minor") or 0)
                    line["description"] = "برگشت ارزش‌گذاری: " + str(original_line.get("description") or "")
                    inverse_lines.append(line)
                try:
                    from datetime import date as _date
                    from rasme_kasebi_persian.core.jalali import gregorian_to_jalali
                    gregorian = str(row["occurred_at"] or "")[:10]
                    jalali_parts = gregorian_to_jalali(_date.fromisoformat(gregorian))
                    jalali = "{:04d}/{:02d}/{:02d}".format(*jalali_parts)
                except Exception:
                    continue
                description = "برگشت ارزش‌گذاری {} برای رویداد {}".format(event_type, original_event_key)
                payload = {
                    "jalali_date": jalali, "gregorian_date": gregorian,
                    "description": description, "source_module": "inventory",
                    "source_type": "inventory_valuation_{}".format(event_type),
                    "source_id": str(row["event_key"]),
                    "source_document_no_snapshot": description,
                    "currency_code": str(original_row["currency_code"] or "IRT"),
                    "idempotency_key": key, "lines": inverse_lines,
                }
                with self.database.transaction() as conn:
                    self._create_posted_journal_in_transaction(conn, payload, actor_user_id)
                existing_keys.add(key)
                posted += 1
                continue

            if event_type == "خرید":
                mapped = purchase_line_map.get(str(details.get("purchase_line_id") or ""))
                if not mapped:
                    continue
                invoice, _line = mapped
                amount -= int(details.get("capitalized_noncredit_vat_minor") or 0)
                if amount <= 0:
                    continue
                debit, credit = "system-account-1141", "system-account-1160"
                description = "انتقال بهای خرید به موجودی کالا {}".format(invoice.get("document_no") or "")
            elif event_type == "فروش":
                mapped = sales_line_map.get(str(details.get("sales_line_id") or ""))
                if not mapped:
                    continue
                invoice, _line = mapped
                debit, credit = "system-account-5250", "system-account-1141"
                description = "ثبت بهای تمام‌شده فروش {}".format(invoice.get("document_no") or "")
            elif event_type == "برگشت فروش":
                mapped = sales_line_map.get(str(details.get("sales_line_id") or ""))
                if not mapped:
                    continue
                invoice, _line = mapped
                invoice = apply_return_date(invoice, sales_service, details.get("sales_return_no"))
                debit, credit = "system-account-1141", "system-account-5250"
                description = "برگشت بهای تمام‌شده فروش {}".format(details.get("sales_return_no") or "")
            elif event_type == "ضایعات برگشت فروش":
                mapped = sales_line_map.get(str(details.get("sales_line_id") or ""))
                if not mapped:
                    continue
                invoice, _line = mapped
                invoice = apply_return_date(invoice, sales_service, details.get("sales_return_no"))
                # Reclassify the returned waste's cost from inventory to the
                # store's waste expense. The paired normal return valuation event
                # credits COGS; this event prevents unusable goods from remaining
                # as an asset and keeps the total expense unchanged.
                debit, credit = "system-account-5300", "system-account-1141"
                description = "ثبت هزینه ضایعات در برگشت فروش {}".format(details.get("sales_return_no") or "")
            elif event_type == "برگشت خرید":
                source = inventory_db.connection.execute(
                    "SELECT source_document_id FROM inventory_sources WHERE id=?", (str(row["source_id"]),)
                ).fetchone()
                invoice_id = str(source[0]) if source and source[0] else ""
                invoice = purchase_invoices.get(invoice_id)
                if not invoice:
                    continue
                if str(details.get("noncredit_input_vat_treatment") or "inventory") == "inventory":
                    amount = max(0, amount - int(details.get("noncredit_vat_reversal_minor") or 0))
                supplier_credit_net_minor = int(details.get("supplier_credit_net_minor") or 0)
                invoice = apply_return_date(invoice, purchase_service, details.get("purchase_return_no"))
                debit, credit = "system-account-1160", "system-account-1141"
                description = "اصلاح موجودی بابت برگشت خرید {}".format(details.get("purchase_return_no") or "")
            else:
                source = inventory_db.connection.execute(
                    "SELECT source_document_id FROM inventory_sources WHERE id=?", (str(row["source_id"]),)
                ).fetchone()
                purchase_invoice = purchase_invoices.get(str(source[0])) if source and source[0] else None
                from datetime import date as _date
                from rasme_kasebi_persian.core.jalali import gregorian_to_jalali
                gregorian = str(row["occurred_at"] or "")[:10]
                try:
                    jalali_parts = gregorian_to_jalali(_date.fromisoformat(gregorian))
                    jalali = "{:04d}/{:02d}/{:02d}".format(*jalali_parts)
                except Exception:
                    continue
                invoice = {
                    "jalali_date": jalali, "gregorian_date": gregorian,
                    "base_currency": (purchase_invoice or {}).get("base_currency") or "IRT",
                }
                if event_type in ("مصرف نمونه", "حواله خروج", "تعدیل منفی", "ضایعات", "ثبت ضایعات"):
                    debit = "system-account-5330" if event_type in ("تعدیل منفی", "ضایعات") else "system-account-5300"
                    credit = "system-account-1141"
                    descriptions = {
                        "مصرف نمونه": "ثبت هزینه نمونه کالا", "حواله خروج": "ثبت هزینه حواله خروج موجودی",
                        "تعدیل منفی": "ثبت هزینه کسری انبارگردانی", "ضایعات": "ثبت هزینه ضایعات کالا",
                        "ثبت ضایعات": "ثبت هزینه ضایعات کالا",
                    }
                    description = "{} {}".format(
                        descriptions[event_type], details.get("document_no") or details.get("sample_dispatch_no") or "")
                elif event_type in ("تکمیل بهای لایهٔ موجودی قدیمی", "اصلاح ارزش‌گذاری موجودی قدیمی"):
                    if value_delta >= 0:
                        debit, credit = "system-account-1141", "system-account-1160"
                    else:
                        debit, credit = "system-account-1160", "system-account-1141"
                    description = "{} {}".format(event_type, details.get("source_document_no") or "")
                else:
                    debit, credit = "system-account-1141", "system-account-4230"
                    descriptions = {"تعدیل مثبت": "ثبت درآمد اضافه انبارگردانی", "ورود تعدیلی": "ثبت ورود تعدیلی موجودی"}
                    description = "{} {}".format(
                        descriptions.get(event_type, "ثبت تعدیل موجودی"), details.get("document_no") or "")

            payload = {
                "jalali_date": invoice.get("jalali_date") or "",
                "gregorian_date": invoice.get("gregorian_date") or "",
                "description": description, "source_module": "inventory",
                "source_type": "inventory_valuation_{}".format(event_type),
                "source_id": str(row["event_key"]),
                "source_document_no_snapshot": description,
                "currency_code": invoice.get("base_currency") or "IRT",
                "idempotency_key": key,
                "lines": [
                    {"account_id": debit, "debit_minor": amount, "description": description},
                    {"account_id": credit, "credit_minor": amount, "description": description},
                ],
            }
            if key not in existing_keys and amount > 0:
                with self.database.transaction() as conn:
                    self._create_posted_journal_in_transaction(conn, payload, actor_user_id)
                existing_keys.add(key)
                posted += 1

            if event_type == "برگشت خرید" and "supplier_credit_net_minor" in details:
                inventory_ex_tax = int(amount or 0)
                variance = self._purchase_return_variance_minor(inventory_ex_tax, supplier_credit_net_minor)
                variance_key = key + ":price-variance"
                if variance and variance_key not in existing_keys:
                    if variance > 0:
                        variance_lines = [
                            {"account_id": "system-account-5350", "debit_minor": variance,
                             "description": "مابه‌التفاوت بهای برگشت خرید"},
                            {"account_id": "system-account-1160", "credit_minor": variance,
                             "description": "تسویه مابه‌التفاوت برگشت خرید"},
                        ]
                    else:
                        variance_lines = [
                            {"account_id": "system-account-1160", "debit_minor": -variance,
                             "description": "تسویه مابه‌التفاوت برگشت خرید"},
                            {"account_id": "system-account-5350", "credit_minor": -variance,
                             "description": "مابه‌التفاوت اعتبار تأمین‌کننده"},
                        ]
                    variance_description = "مابه‌التفاوت بهای برگشت خرید {}".format(details.get("purchase_return_no") or "")
                    variance_payload = {
                        "jalali_date": invoice.get("jalali_date") or "",
                        "gregorian_date": invoice.get("gregorian_date") or "",
                        "description": variance_description, "source_module": "inventory",
                        "source_type": "inventory_purchase_return_price_variance",
                        "source_id": str(row["event_key"]),
                        "source_document_no_snapshot": variance_description,
                        "currency_code": invoice.get("base_currency") or "IRT",
                        "idempotency_key": variance_key, "lines": variance_lines,
                    }
                    with self.database.transaction() as conn:
                        self._create_posted_journal_in_transaction(conn, variance_payload, actor_user_id)
                    existing_keys.add(variance_key)
                    posted += 1
        return posted

    @staticmethod
    def _tax_net_accounts(creditable, noncreditable, treatment, document_type):
        """Return final debit-positive account balances represented by one tax document."""
        creditable = int(creditable or 0)
        noncreditable = int(noncreditable or 0)
        sign = -1 if document_type in ("purchase_return", "sales_return") else 1
        result = {}
        if document_type in ("purchase_invoice", "purchase_return"):
            if creditable:
                result["system-account-1195"] = sign * creditable
            if noncreditable:
                result["system-account-1160"] = -sign * (creditable + noncreditable)
                target = "system-account-1141" if treatment == "inventory" else "system-account-5340"
                result[target] = sign * noncreditable
            elif creditable:
                result["system-account-1160"] = -sign * creditable
        elif document_type in ("sales_invoice", "sales_return"):
            # Output VAT is already posted by the sales-classification journal;
            # this register records the tax snapshot without duplicating that GL entry.
            return {}
        return {key: value for key, value in result.items() if value}

    def _insert_tax_register_snapshot(self, document_type, document, creditable=0,
                                      noncreditable=0, output_vat=0, treatment="",
                                      actor_user_id="system", post_journal=False):
        """Append a tax-register snapshot and post only the delta to the tax sub-ledger."""
        document_id = str(document.get("id") or "")
        if not document_id:
            return False
        creditable, noncreditable, output_vat = int(creditable or 0), int(noncreditable or 0), int(output_vat or 0)
        net_accounts = self._tax_net_accounts(creditable, noncreditable, treatment, document_type)
        snapshot = {
            "document_type": document_type, "document_id": document_id,
            "document_no": str(document.get("document_no") or ""),
            "document_date": str(document.get("gregorian_date") or ""),
            "creditable": creditable, "noncreditable": noncreditable,
            "output_vat": output_vat, "treatment": str(treatment or ""),
            "account_net": net_accounts,
        }
        raw = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        snapshot_hash = __import__("hashlib").sha256(raw.encode("utf-8")).hexdigest()
        source_key = "{}:{}:{}".format(document_type, document_id, snapshot_hash)
        if self.database.connection.execute(
                "SELECT 1 FROM accounting_tax_register WHERE source_key=?", (source_key,)).fetchone():
            return False
        previous = self.database.connection.execute(
            "SELECT account_net_json FROM accounting_tax_register WHERE document_type=? AND document_id=? "
            "ORDER BY created_at DESC,id DESC LIMIT 1", (document_type, document_id)).fetchone()
        old_net = json.loads(previous[0] or "{}") if previous else {}
        delta = {}
        for account_id in set(old_net) | set(net_accounts):
            amount = int(net_accounts.get(account_id, 0)) - int(old_net.get(account_id, 0))
            if amount:
                delta[account_id] = amount
        journal_id = ""
        if post_journal and delta:
            debit_total = sum(value for value in delta.values() if value > 0)
            credit_total = -sum(value for value in delta.values() if value < 0)
            if debit_total != credit_total:
                raise AccountingValidationError("سند تفکیک مالیات متوازن نیست؛ ثبت مالیاتی متوقف شد.")
            if debit_total:
                # Corrections after the first tax snapshot are dated today so a
                # closed historical period is never silently modified.
                is_adjustment = bool(previous)
                if is_adjustment:
                    today = date.today()
                    from rasme_kasebi_persian.core.jalali import format_jalali
                    gregorian_date = today.isoformat()
                    jalali_date = format_jalali(today, persian_digits=False)
                    description = "اصلاح تفکیک مالیات سند {}".format(snapshot["document_no"])
                else:
                    gregorian_date = snapshot["document_date"]
                    jalali_date = str(document.get("jalali_date") or "")
                    description = "تفکیک مالیات خرید سند {}".format(snapshot["document_no"])
                lines = []
                for account_id, value in sorted(delta.items()):
                    lines.append({
                        "account_id": account_id,
                        "debit_minor": value if value > 0 else 0,
                        "credit_minor": -value if value < 0 else 0,
                        "party_id": (str(document.get("supplier_party_id") or "")
                                     if account_id == "system-account-2100" else ""),
                        "description": description,
                    })
                payload = {
                    "jalali_date": jalali_date, "gregorian_date": gregorian_date,
                    "description": description, "source_module": "tax",
                    "source_type": "tax_{}".format(document_type),
                    "source_id": document_id,
                    "source_document_no_snapshot": snapshot["document_no"],
                    "currency_code": str(document.get("base_currency") or "IRT"),
                    "idempotency_key": "tax:{}".format(source_key),
                    "lines": lines,
                }
                with self.database.transaction() as conn:
                    journal_id, _journal_no = self._create_posted_journal_in_transaction(
                        conn, payload, actor_user_id)
        now = _now_text()
        report_sign = -1 if document_type in ("purchase_return", "sales_return") else 1
        with self.database.transaction() as conn:
            conn.execute("""INSERT INTO accounting_tax_register(
                id,source_key,document_type,document_id,document_no_snapshot,document_date,
                party_id,party_name_snapshot,currency_code,input_creditable_minor,
                input_noncreditable_minor,output_vat_minor,noncredit_treatment,
                account_net_json,snapshot_hash,journal_id,created_at,created_by_user_id
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (_new_id(), source_key, document_type, document_id,
                 snapshot["document_no"], snapshot["document_date"],
                 str(document.get("supplier_party_id") or document.get("customer_party_id") or ""),
                 str(document.get("supplier_name_snapshot") or document.get("customer_name_snapshot") or ""),
                 str(document.get("base_currency") or "IRT"), report_sign * creditable,
                 report_sign * noncreditable, output_vat, str(treatment or ""),
                 json.dumps(net_accounts, ensure_ascii=False, sort_keys=True),
                 snapshot_hash, journal_id, now, str(actor_user_id or "system")))
        return True

    def _sync_purchase_tax_register(self, purchase_service, actor_user_id="system"):
        if purchase_service is None:
            return 0
        inserted = 0
        service_db = getattr(purchase_service, "database", None)
        connection = getattr(service_db, "connection", None)

        def outbox_payloads(reference_id, event_type, line_id=None):
            if connection is None:
                return []
            try:
                if line_id is not None:
                    rows = connection.execute(
                        "SELECT payload_json FROM purchase_outbox WHERE reference_id=? "
                        "AND reference_line_id=? AND event_type=? ORDER BY created_at DESC,id DESC LIMIT 1",
                        (str(reference_id), str(line_id), str(event_type)),
                    ).fetchall()
                else:
                    rows = connection.execute(
                        "SELECT payload_json FROM purchase_outbox WHERE reference_id=? "
                        "AND event_type=? ORDER BY created_at,id",
                        (str(reference_id), str(event_type)),
                    ).fetchall()
                return [json.loads(row[0]) for row in rows]
            except Exception:
                return []

        for invoice_header in purchase_service.list_invoices(status="تأییدشده"):
            invoice = purchase_service.get_invoice(invoice_header["id"])
            if not invoice:
                continue
            payload_rows = []
            for line in invoice.get("lines", ()):
                payload_rows.extend(outbox_payloads(invoice["id"], "ورود خرید", line.get("id")))
                if connection is None:
                    for candidate in (line, invoice):
                        treatment_hint = candidate.get("noncredit_input_vat_treatment")
                        if treatment_hint in ("inventory", "expense"):
                            payload_rows.append({"noncredit_input_vat_treatment": treatment_hint})
            treatment = next((str(item.get("noncredit_input_vat_treatment"))
                              for item in payload_rows
                              if item.get("noncredit_input_vat_treatment") in ("inventory", "expense")), "")
            noncreditable = int(invoice.get("input_vat_noncredit_minor") or 0)
            creditable = int(invoice.get("input_vat_credit_minor") or 0)
            # Credit-only input VAT is fully classifiable without an outbox treatment
            # snapshot; the treatment is needed only for non-creditable VAT.
            if noncreditable and not treatment:
                continue
            if not creditable and not noncreditable:
                continue
            if self._insert_tax_register_snapshot(
                    "purchase_invoice", invoice, creditable, noncreditable, 0,
                    treatment, actor_user_id, post_journal=True):
                inserted += 1

        list_returns = getattr(purchase_service, "list_returns", None)
        get_return = getattr(purchase_service, "get_return", None)
        if callable(list_returns):
            for return_header in list_returns() or ():
                returned = get_return(return_header["id"]) if callable(get_return) else return_header
                if not returned:
                    continue
                payloads = outbox_payloads(returned["id"], "برگشت خرید")
                treatment = next((str(item.get("noncredit_input_vat_treatment"))
                                  for item in payloads
                                  if item.get("noncredit_input_vat_treatment") in ("inventory", "expense")), "")
                creditable = sum(int(line.get("input_credit_reversal_minor") or 0)
                                 for line in returned.get("lines", ()))
                noncreditable = sum(int(item.get("noncredit_vat_reversal_minor") or 0) for item in payloads)
                if noncreditable and not treatment:
                    continue
                if not creditable and not noncreditable:
                    continue
                if self._insert_tax_register_snapshot(
                        "purchase_return", returned, creditable, noncreditable, 0,
                        treatment, actor_user_id, post_journal=True):
                    inserted += 1
        return inserted

    def _sync_sales_tax_register(self, sales_service, actor_user_id="system"):
        if sales_service is None:
            return 0
        inserted = 0
        for invoice_header in sales_service.list_invoices(status="تأییدشده"):
            invoice = sales_service.get_invoice(invoice_header["id"])
            if not invoice:
                continue
            output_vat = int(invoice.get("output_vat_minor", invoice.get("vat_amount_minor", 0)) or 0)
            if self._insert_tax_register_snapshot(
                    "sales_invoice", invoice, 0, 0, output_vat, "", actor_user_id, post_journal=False):
                inserted += 1
        for return_header in sales_service.list_returns():
            returned = sales_service.get_return(return_header["id"])
            if not returned:
                continue
            output_vat = -int(returned.get("vat_credit_minor") or 0)
            if self._insert_tax_register_snapshot(
                    "sales_return", returned, 0, 0, output_vat, "", actor_user_id, post_journal=False):
                inserted += 1
        return inserted

    def sync_tax_register(self, sales_service=None, purchase_service=None, actor_user_id="system"):
        """Synchronize confirmed invoice tax snapshots without running unrelated ledgers."""
        return {
            "purchase_entries": self._sync_purchase_tax_register(purchase_service, actor_user_id),
            "sales_entries": self._sync_sales_tax_register(sales_service, actor_user_id),
        }

    def get_tax_register_report(self, start_date="", end_date="", document_type=""):
        """Return an immutable tax-register projection and grouped totals."""
        clauses, params = [], []
        if start_date:
            clauses.append("document_date>=?"); params.append(str(start_date))
        if end_date:
            clauses.append("document_date<=?"); params.append(str(end_date))
        if document_type:
            clauses.append("document_type=?"); params.append(str(document_type))
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        rows = [dict(row) for row in self.database.connection.execute(
            "SELECT * FROM accounting_tax_register" + where + " ORDER BY document_date,created_at,id", params
        ).fetchall()]
        totals = {"input_creditable_minor": 0, "input_noncreditable_minor": 0, "output_vat_minor": 0}
        for row in rows:
            totals["input_creditable_minor"] += int(row["input_creditable_minor"] or 0)
            totals["input_noncreditable_minor"] += int(row["input_noncreditable_minor"] or 0)
            totals["output_vat_minor"] += int(row["output_vat_minor"] or 0)
        totals["net_tax_minor"] = totals["output_vat_minor"] - totals["input_creditable_minor"]
        return {"rows": rows, "totals": totals}

    def sync_operational_documents(self, sales_service=None, purchase_service=None, actor_user_id="system", consignment_service=None, base_currency="IRT"):
        """Post confirmed sales/purchase invoices and their returns once into the GL.

        Confirmed sales are released from clearing only when the source snapshots
        reconcile to store sales, consignment commission, customer freight, and VAT.
        Purchases remain in a clearing asset until inventory-cost valuation is available.
        """
        # Calls from UI pages may pass module-gated proxies. Keep ordinary UI
        # methods gated, but use the core objects for this authorized internal
        # cross-database reconciliation so source-table reads cannot fail with
        # ``AttributeError: database``.
        sales_service = _unwrap_internal_sync_service(sales_service)
        purchase_service = _unwrap_internal_sync_service(purchase_service)
        consignment_service = _unwrap_internal_sync_service(consignment_service)
        counts = {"sales_invoices": 0, "sales_returns": 0,
                  "purchase_invoices": 0, "purchase_returns": 0}

        # Dashboard refresh used to perform one existence SELECT per historical
        # document and one INSERT OR IGNORE transaction per source invoice, even
        # when every item had already been synchronized.  Load the small set of
        # operational idempotency keys once and skip completed rows in memory.
        existing_keys = set(row[0] for row in self.database.connection.execute(
            """SELECT idempotency_key FROM accounting_journals
               WHERE idempotency_key LIKE 'sales:receivable-%'
                  OR idempotency_key LIKE 'purchases:payable-%'"""
        ).fetchall())
        existing_source_documents = set(
            (str(row[0]), str(row[1])) for row in self.database.connection.execute(
                "SELECT document_type,document_id FROM accounting_source_documents"
            ).fetchall()
        )

        def post_once(payload):
            key = payload.get("idempotency_key")
            if key in existing_keys:
                return False
            with self.database.transaction() as conn:
                self._create_posted_journal_in_transaction(conn, payload, actor_user_id)
            existing_keys.add(key)
            return True

        def store_source_document(document_type, invoice):
            key = (str(document_type), str(invoice["id"]))
            if key in existing_source_documents:
                return False
            with self.database.transaction() as conn:
                conn.execute("""INSERT OR IGNORE INTO accounting_source_documents(
                    document_type,document_id,document_no_snapshot,document_date,party_id,
                    party_name_snapshot,currency_code,original_amount_minor,created_at)
                    VALUES(?,?,?,?,?,?,?,?,?)""",
                    (document_type, str(invoice["id"]), str(invoice["document_no"]),
                     str(invoice["gregorian_date"]),
                     str(invoice.get("customer_party_id") or invoice.get("supplier_party_id") or ""),
                     str(invoice.get("customer_name_snapshot") or invoice.get("supplier_name_snapshot") or ""),
                     str(invoice["base_currency"]), self._minor(invoice.get("final_amount_minor", 0)), _now_text()))
            existing_source_documents.add(key)
            return True

        if sales_service is not None:
            for invoice in sales_service.list_invoices(status="تأییدشده"):
                amount = self._minor(invoice.get("final_amount_minor", 0))
                if amount <= 0:
                    continue
                payload = {
                    "jalali_date": invoice["jalali_date"], "gregorian_date": invoice["gregorian_date"],
                    "description": "ثبت مطالبات فاکتور فروش {}".format(invoice["document_no"]),
                    "source_module": "sales", "source_type": "receivable_invoice",
                    "source_id": invoice["id"], "source_document_no_snapshot": invoice["document_no"],
                    "currency_code": invoice["base_currency"],
                    "idempotency_key": "sales:receivable-invoice:{}".format(invoice["id"]),
                    "lines": [
                        {"account_id": "system-account-1130", "debit_minor": amount,
                         "party_id": invoice["customer_party_id"],
                         "description": "مطالبه مشتری بابت فاکتور {}".format(invoice["document_no"]),
                         "source_line_id": invoice["id"]},
                        {"account_id": "system-account-2500", "credit_minor": amount,
                         "description": "مبلغ فروش در انتظار تفکیک حسابداری",
                         "source_line_id": invoice["id"]},
                    ],
                }
                if post_once(payload):
                    counts["sales_invoices"] += 1
                store_source_document("sales_invoice", invoice)
            for ret in sales_service.list_returns():
                amount = self._minor(ret.get("customer_credit_minor", 0))
                if amount <= 0:
                    continue
                payload = {
                    "jalali_date": ret["jalali_date"], "gregorian_date": ret["gregorian_date"],
                    "description": "اصلاح طلب مشتری بابت برگشت فروش {}".format(ret["document_no"]),
                    "source_module": "sales", "source_type": "receivable_return",
                    "source_id": ret["id"], "source_document_no_snapshot": ret["document_no"],
                    "currency_code": ret["base_currency"],
                    "idempotency_key": "sales:receivable-return:{}".format(ret["id"]),
                    "lines": [
                        {"account_id": "system-account-2500", "debit_minor": amount,
                         "description": "اصلاح مبلغ فروش بابت برگشت", "source_line_id": ret["sales_invoice_id"]},
                        {"account_id": "system-account-1130", "credit_minor": amount,
                         "party_id": ret["customer_party_id"],
                         "description": "کاهش طلب مشتری بابت برگشت {}".format(ret["document_no"]),
                         "source_line_id": ret["sales_invoice_id"]},
                    ],
                }
                if post_once(payload):
                    counts["sales_returns"] += 1

        if purchase_service is not None:
            for invoice in purchase_service.list_invoices(status="تأییدشده"):
                amount = self._minor(invoice.get("final_amount_minor", 0))
                if amount <= 0:
                    continue
                payload = {
                    "jalali_date": invoice["jalali_date"], "gregorian_date": invoice["gregorian_date"],
                    "description": "ثبت بدهی تأمین‌کننده بابت خرید {}".format(invoice["document_no"]),
                    "source_module": "purchases", "source_type": "payable_invoice",
                    "source_id": invoice["id"], "source_document_no_snapshot": invoice["document_no"],
                    "currency_code": invoice["base_currency"],
                    "idempotency_key": "purchases:payable-invoice:{}".format(invoice["id"]),
                    "lines": [
                        {"account_id": "system-account-1160", "debit_minor": amount,
                         "description": "خرید قطعی در انتظار طبقه‌بندی", "source_line_id": invoice["id"]},
                        {"account_id": "system-account-2100", "credit_minor": amount,
                         "party_id": invoice["supplier_party_id"],
                         "description": "بدهی تأمین‌کننده بابت فاکتور {}".format(invoice["document_no"]),
                         "source_line_id": invoice["id"]},
                    ],
                }
                if post_once(payload):
                    counts["purchase_invoices"] += 1
                store_source_document("purchase_invoice", invoice)
            for ret in purchase_service.list_returns():
                amount = self._minor(ret.get("supplier_credit_minor", 0))
                if amount <= 0:
                    continue
                payload = {
                    "jalali_date": ret["jalali_date"], "gregorian_date": ret["gregorian_date"],
                    "description": "اصلاح بدهی تأمین‌کننده بابت برگشت خرید {}".format(ret["document_no"]),
                    "source_module": "purchases", "source_type": "payable_return",
                    "source_id": ret["id"], "source_document_no_snapshot": ret["document_no"],
                    "currency_code": ret["base_currency"],
                    "idempotency_key": "purchases:payable-return:{}".format(ret["id"]),
                    "lines": [
                        {"account_id": "system-account-2100", "debit_minor": amount,
                         "party_id": ret["supplier_party_id"],
                         "description": "کاهش بدهی تأمین‌کننده بابت برگشت", "source_line_id": ret["purchase_invoice_id"]},
                        {"account_id": "system-account-1160", "credit_minor": amount,
                         "description": "اصلاح خرید در انتظار طبقه‌بندی", "source_line_id": ret["purchase_invoice_id"]},
                    ],
                }
                if post_once(payload):
                    counts["purchase_returns"] += 1

        # The owner subledger is synchronized from operational commission
        # entries and confirmed waybill costs. Both operations are idempotent;
        # changed values create dated adjustment journals rather than editing
        # prior posted records.
        if sales_service is not None:
            self._sync_owner_commissions(sales_service, actor_user_id, consignment_service)
        if consignment_service is not None:
            self._sync_owner_consignment_costs(
                consignment_service, sales_service, base_currency, actor_user_id)
        if sales_service is not None:
            # Run after owner-cost synchronization. A waybill cost that has not
            # yet been matched to a cash expense changes the clearing residual;
            # the classifier intentionally leaves that invoice in clearing
            # until the amount is fully explained instead of calling it income.
            self._sync_sales_revenue_classification(sales_service, actor_user_id)
        counts["inventory_valuation_journals"] = self._sync_inventory_valuation_journals(
            sales_service=sales_service, purchase_service=purchase_service, actor_user_id=actor_user_id,
        )
        counts["tax_register_entries"] = self._sync_sales_tax_register(sales_service, actor_user_id)
        counts["tax_register_entries"] += self._sync_purchase_tax_register(purchase_service, actor_user_id)

        # A previous confirmation may have committed the invoice but failed to
        # post a broker-accrual journal. Retry the durable outbox here as well;
        # its idempotency keys protect against duplicate postings. Do this after
        # owner/revenue synchronization so a broker failure cannot skip those
        # other repairable steps.
        broker_sync = getattr(sales_service, "sync_broker_accounting_outbox", None) if sales_service is not None else None
        if callable(broker_sync):
            broker_posted = 0
            broker_failed = []
            broker_pending = 0
            for _attempt in range(20):
                result = broker_sync(actor_user_id, limit=100) or {}
                broker_posted += int(result.get("posted") or 0)
                broker_failed.extend(result.get("failed") or ())
                broker_pending = int(result.get("pending") or 0)
                # Stop if we hit a real posting error, drained the queue, or made
                # no progress. If over 100 items remain, continue in safe batches.
                if broker_failed or broker_pending <= 0 or int(result.get("posted") or 0) <= 0:
                    break
            counts["broker_commission_journals"] = broker_posted
            counts["broker_commission_pending"] = broker_pending
            if broker_failed or broker_pending:
                details = ""
                if broker_failed:
                    first = dict(broker_failed[0] or {})
                    details = "؛ جزئیات: {}".format(str(first.get("error") or "خطای ثبت سند")[:250])
                raise AccountingValidationError(
                    "همگام‌سازی دفترکل کامل نشد؛ {} رویداد پورسانت واسطه هنوز ثبت نشده است{}. "
                    "پس از رفع علت، همگام‌سازی را دوباره اجرا کنید؛ ثبت‌ها با کلید یکتا از تکرار جلوگیری می‌کنند.".format(
                        broker_pending, details)
                )
        else:
            counts["broker_commission_journals"] = 0
            counts["broker_commission_pending"] = 0
        return counts

    def can_revise_operational_invoice(self, document_type, document_id, proposed_amount_minor=None):
        """Check whether an operational invoice can be version-corrected in the GL.

        Existing receipts/payments and advance applications remain attached to the
        same invoice during a revision. They are not a blanket blocker: a revision
        is safe when the proposed invoice amount still covers all active settlement.
        """
        document_type = str(document_type or "").strip()
        document_id = str(document_id or "").strip()
        if document_type not in ("sales_invoice", "purchase_invoice") or not document_id:
            return {"allowed": False, "registered": False,
                    "reason": "مشخصات فاکتور برای بررسی دفترکل معتبر نیست."}
        source = self.database.connection.execute(
            "SELECT * FROM accounting_source_documents WHERE document_type=? AND document_id=?",
            (document_type, document_id),
        ).fetchone()
        if not source:
            return {"allowed": True, "registered": False, "reason": "فاکتور هنوز در دفترکل ثبت نشده است."}
        source = dict(source)
        if document_type == "sales_invoice":
            module, allowed_types = "sales", ("receivable_invoice", "receivable_invoice_revision")
        else:
            module, allowed_types = "purchases", ("payable_invoice", "payable_invoice_revision")
        placeholders = ",".join("?" for _ in allowed_types)
        journal = self.database.connection.execute(
            """SELECT j.* FROM accounting_journals j
               WHERE j.source_module=? AND j.source_id=? AND j.source_type IN ({})
                 AND j.status='posted'
                 AND NOT EXISTS(SELECT 1 FROM accounting_journals r WHERE r.reversal_of_journal_id=j.id)
               ORDER BY CASE WHEN j.source_type LIKE '%revision' THEN 1 ELSE 0 END DESC,
                        COALESCE(j.posted_at,j.created_at) DESC,j.created_at DESC
               LIMIT 1""".format(placeholders),
            (module, document_id) + tuple(allowed_types),
        ).fetchone()
        if not journal:
            # A zero-value invoice can legitimately have a source-document mirror
            # but no active journal after its prior positive journal was reversed.
            if int(source.get("original_amount_minor") or 0) == 0:
                journal_id = None
            else:
                return {"allowed": False, "registered": True,
                        "reason": "سند فعال متناظر فاکتور در دفترکل پیدا نشد؛ ابتدا مغایرت دفترکل بررسی شود."}
        else:
            journal_id = str(journal["id"])
        allocation_row = self.database.connection.execute(
            """SELECT COALESCE(SUM(CASE WHEN a.amount_minor>0 THEN a.amount_minor ELSE 0 END),0) AS amount
               FROM cash_transaction_allocations a
               JOIN cash_transactions t ON t.id=a.transaction_id
               WHERE a.allocation_type=? AND a.document_id=? AND t.status='posted'""",
            (document_type, document_id),
        ).fetchone()
        cash_allocated = int(allocation_row["amount"] if allocation_row else 0)
        advance_row = self.database.connection.execute(
            """SELECT COALESCE(SUM(CASE WHEN a.amount_minor>0 THEN a.amount_minor ELSE 0 END),0) AS amount
               FROM cash_advance_applications a
               JOIN accounting_journals j ON j.id=a.journal_id
               WHERE a.document_type=? AND a.document_id=? AND j.status IN ('posted','reversed')""",
            (document_type, document_id),
        ).fetchone()
        advance_applied = int(advance_row["amount"] if advance_row else 0)
        club_credit_row = self.database.connection.execute(
            """SELECT COALESCE(SUM(a.amount_minor),0) AS amount
               FROM customer_club_credit_applications a JOIN accounting_journals j ON j.id=a.journal_id
               WHERE a.invoice_id=? AND j.status='posted'
                 AND NOT EXISTS(SELECT 1 FROM accounting_journals r WHERE r.reversal_of_journal_id=j.id)""",
            (document_id,),
        ).fetchone()
        club_credit_applied = int(club_credit_row["amount"] if club_credit_row else 0)
        settled_amount = cash_allocated + advance_applied + club_credit_applied
        current_amount = int(source.get("original_amount_minor") or 0)
        if settled_amount > current_amount:
            return {"allowed": False, "registered": True,
                    "reason": "جمع دریافت/پرداخت و پیش‌پرداخت تخصیص‌یافته از مبلغ فعلی فاکتور بیشتر است؛ ابتدا مغایرت تخصیص‌ها بررسی شود.",
                    "cash_allocated_minor": cash_allocated, "advance_applied_minor": advance_applied,
                    "club_credit_applied_minor": club_credit_applied, "settled_amount_minor": settled_amount}
        if proposed_amount_minor is not None:
            try:
                proposed_amount = self._minor(proposed_amount_minor)
            except Exception:
                proposed_amount = -1
            if proposed_amount < settled_amount:
                return {"allowed": False, "registered": True,
                        "reason": "مبلغ نسخهٔ جدید نمی‌تواند از جمع دریافت/پرداخت و پیش‌پرداخت تخصیص‌یافته کمتر باشد. مبلغ تخصیص‌یافته: {}؛ حداقل مبلغ فاکتور جدید: {}.".format(
                            settled_amount, settled_amount),
                        "cash_allocated_minor": cash_allocated, "advance_applied_minor": advance_applied,
                        "settled_amount_minor": settled_amount}
        # Return documents and unrelated operational/accounting journals must not
        # be swept into an invoice revision. Cash allocations and advance journals
        # are explicitly preserved and therefore excluded from this extra check.
        placeholders = ",".join("?" for _ in allowed_types)
        extra = self.database.connection.execute(
            """SELECT 1 FROM accounting_journal_lines l
               JOIN accounting_journals j ON j.id=l.journal_id
               WHERE l.source_line_id=? AND j.status='posted'
                 AND COALESCE(j.source_type,'')<>'reversal'
                 AND NOT (j.source_module=? AND j.source_type IN ({}))
                 AND NOT (j.source_module='cashbank' AND j.source_type IN ('cash_receipt','cash_payment','advance_application'))
                 AND NOT (j.source_module='customer_club' AND j.source_type='credit_application')
               LIMIT 1""".format(placeholders),
            (document_id, module) + tuple(allowed_types),
        ).fetchone()
        if extra:
            return {"allowed": False, "registered": True,
                    "reason": "اسناد حسابداری دیگری به این فاکتور متصل است؛ برای جلوگیری از مغایرت، اصلاح باید بررسی شود."}
        result = {"allowed": True, "registered": True, "reason": "",
                  "source_document": source, "journal_id": journal_id,
                  "cash_allocated_minor": cash_allocated,
                  "advance_applied_minor": advance_applied,
                  "settled_amount_minor": settled_amount,
                  "remaining_after_revision_minor": (None if proposed_amount_minor is None else
                      self._minor(proposed_amount_minor) - settled_amount)}
        if journal_id:
            result["journal_no"] = str(journal["journal_no"])
        return result

    def can_revise_owner_commissions(self, owner_party_ids):
        """Allow commission recalculation only while owners' payable balances are unpaid.

        Owner payments are allocated against the owner's total balance, not a single
        invoice. Therefore any posted owner-balance payment conservatively blocks
        editing commissions for that owner until a dedicated allocation reversal exists.
        """
        owners = sorted({str(value).strip() for value in (owner_party_ids or ()) if str(value or "").strip()})
        if not owners:
            return {"allowed": True, "reason": "", "checked_owner_ids": []}
        placeholders = ",".join("?" for _ in owners)
        row = self.database.connection.execute(
            """SELECT a.party_id,a.party_name_snapshot,t.transaction_no
               FROM cash_transaction_allocations a
               JOIN cash_transactions t ON t.id=a.transaction_id
               WHERE a.allocation_type='cargo_owner_balance' AND t.status='posted'
                 AND t.transaction_type='payment' AND a.party_id IN ({})
               ORDER BY t.transaction_date,t.created_at LIMIT 1""".format(placeholders),
            tuple(owners),
        ).fetchone()
        if row:
            return {"allowed": False,
                    "reason": "برای صاحب بار «{}» پرداخت قطعی {} ثبت شده است؛ چون پرداخت به ماندهٔ کلی صاحب بار تخصیص می‌یابد، اصلاح حق‌العمل این فاکتور تا تعیین تکلیف آن پرداخت مجاز نیست.".format(
                        row["party_name_snapshot"], row["transaction_no"]),
                    "checked_owner_ids": owners}
        return {"allowed": True, "reason": "", "checked_owner_ids": owners}

    def _invoice_removal_linked_journals(self, document_type, document_id,
                                        valuation_event_keys=(), related_line_ids=()):
        """Return active journals tied to an operational invoice, including any unexpected links."""
        document_type = str(document_type or "").strip()
        document_id = str(document_id or "").strip()
        if document_type not in ("sales_invoice", "purchase_invoice") or not document_id:
            raise AccountingValidationError("نوع و شناسه فاکتور برای بررسی حذف معتبر نیست.")
        module = "sales" if document_type == "sales_invoice" else "purchases"
        allowed_types = ({"receivable_invoice", "receivable_invoice_revision", "sales_revenue_classification"}
                         if document_type == "sales_invoice" else
                         {"payable_invoice", "payable_invoice_revision"})
        tax_document_types = ({"tax_sales_invoice", "tax_sales_return"}
                              if document_type == "sales_invoice" else
                              {"tax_purchase_invoice", "tax_purchase_return"})
        event_keys = [str(value) for value in (valuation_event_keys or ()) if str(value or "").strip()]
        linked_ids = sorted({document_id}.union(str(value) for value in (related_line_ids or ()) if str(value or "").strip()))
        conditions = ["j.source_id=?"]
        params = [document_id]
        if linked_ids:
            conditions.append("l.source_line_id IN ({})".format(",".join("?" for _ in linked_ids)))
            params.extend(linked_ids)
        for key in event_keys:
            conditions.append("j.source_id LIKE ?" if ("%" in key or "_" in key) else "j.source_id=?")
            params.append(key)
        rows = self.database.connection.execute(
            """SELECT DISTINCT j.id,j.journal_no,j.gregorian_date,j.source_module,j.source_type,j.source_id,
                      j.status,j.reversal_of_journal_id
               FROM accounting_journals j
               LEFT JOIN accounting_journal_lines l ON l.journal_id=j.id
               WHERE j.status='posted' AND COALESCE(j.source_type,'')<>'reversal'
                 AND NOT EXISTS(SELECT 1 FROM accounting_journals r WHERE r.reversal_of_journal_id=j.id)
                 AND ({})
               ORDER BY j.gregorian_date,j.created_at,j.id""".format(" OR ".join(conditions)),
            params,
        ).fetchall()
        allowed, unexpected = [], []
        def is_valuation_key(value):
            for key in event_keys:
                if "%" in key or "_" in key:
                    # LIKE wildcard matching, with a tiny local matcher so the
                    # result is independent of database-specific collation.
                    pattern = key.replace("%", "*").replace("_", "?")
                    import fnmatch
                    if fnmatch.fnmatchcase(str(value or ""), pattern):
                        return True
                elif str(value or "") == key:
                    return True
            return False
        for raw in rows:
            row = dict(raw)
            if row["source_module"] == module and row["source_id"] == document_id and row["source_type"] in allowed_types:
                allowed.append(row)
            elif row["source_module"] == "tax" and row["source_id"] == document_id and row["source_type"] in tax_document_types:
                allowed.append(row)
            elif (row["source_module"] == "inventory"
                  and str(row["source_type"] or "").startswith("inventory_valuation_")
                  and is_valuation_key(row["source_id"])):
                allowed.append(row)
            else:
                unexpected.append(row)
        return allowed, unexpected

    def check_invoice_removal(self, document_type, document_id, valuation_event_keys=(),
                              related_line_ids=(), owner_party_ids=(), commission_entry_ids=(),
                              allow_settled_chain_purge=False, actor_user_id=""):
        """Validate invoice removal; only owner-confirmed chain purge may include settlements."""
        allow_settled_chain_purge = bool(allow_settled_chain_purge)
        if allow_settled_chain_purge:
            owner_check = getattr(self, "is_system_owner", None)
            if not callable(owner_check) or not owner_check(str(actor_user_id or "")):
                raise AccountingValidationError("حذف زنجیرهٔ دارای پرداخت فقط برای مدیر اصلی مجاز است.")
        document_type = str(document_type or "").strip()
        document_id = str(document_id or "").strip()
        allocation_type = document_type
        if document_type not in ("sales_invoice", "purchase_invoice") or not document_id:
            raise AccountingValidationError("مشخصات فاکتور برای بررسی حذف معتبر نیست.")
        cash = self.database.connection.execute(
            """SELECT COALESCE(SUM(CASE WHEN a.amount_minor>0 THEN a.amount_minor ELSE 0 END),0) AS amount
               FROM cash_transaction_allocations a
               JOIN cash_transactions t ON t.id=a.transaction_id
               WHERE a.allocation_type=? AND a.document_id=? AND t.status IN ('posted','reversed')""",
            (allocation_type, document_id),
        ).fetchone()
        cash_amount = int(cash["amount"] if cash else 0)
        if cash_amount > 0 and not allow_settled_chain_purge:
            raise AccountingValidationError(
                "برای این فاکتور سابقهٔ پرداخت یا دریافت ثبت‌شده به مبلغ {} وجود دارد؛ حذف عادی مجاز نیست.".format(cash_amount))
        advance = self.database.connection.execute(
            """SELECT COALESCE(SUM(CASE WHEN a.amount_minor>0 THEN a.amount_minor ELSE 0 END),0) AS amount
               FROM cash_advance_applications a
               JOIN accounting_journals j ON j.id=a.journal_id
               WHERE a.document_type=? AND a.document_id=? AND j.status IN ('posted','reversed')""",
            (document_type, document_id),
        ).fetchone()
        advance_amount = int(advance["amount"] if advance else 0)
        if advance_amount > 0 and not allow_settled_chain_purge:
            raise AccountingValidationError(
                "برای این فاکتور سابقهٔ پیش‌پرداخت/پیش‌دریافت به مبلغ {} ثبت شده است؛ حذف عادی مجاز نیست.".format(advance_amount))
        club_credit = self.database.connection.execute(
            """SELECT COALESCE(SUM(a.amount_minor),0) AS amount
               FROM customer_club_credit_applications a JOIN accounting_journals j ON j.id=a.journal_id
               WHERE a.invoice_id=? AND j.status IN ('posted','reversed')""",
            (document_id,),
        ).fetchone()
        club_credit_amount = int(club_credit["amount"] if club_credit else 0)
        if club_credit_amount > 0 and not allow_settled_chain_purge:
            raise AccountingValidationError(
                "برای این فاکتور سابقهٔ تخصیص اعتبار خرید باشگاه به مبلغ {} ثبت شده است؛ حذف عادی مجاز نیست.".format(club_credit_amount))
        commission_ids = sorted({str(value) for value in (commission_entry_ids or ()) if str(value or "").strip()})
        if document_type == "sales_invoice":
            clauses = ["a.invoice_id=?"]
            owner_params = [document_id]
            if commission_ids:
                clauses.append("a.commission_entry_id IN ({})".format(",".join("?" for _ in commission_ids)))
                owner_params.extend(commission_ids)
            owner_paid = self.database.connection.execute(
                """SELECT COALESCE(SUM(CASE WHEN a.amount_minor>0 THEN a.amount_minor ELSE 0 END),0) AS amount
                   FROM cash_transaction_owner_allocations a
                   JOIN cash_transactions t ON t.id=a.transaction_id
                   WHERE t.status='posted' AND ({})""".format(" OR ".join(clauses)),
                owner_params,
            ).fetchone()
            if int(owner_paid["amount"] if owner_paid else 0) > 0 and not allow_settled_chain_purge:
                raise AccountingValidationError("برای حق‌العمل مرتبط با این فاکتور پرداخت صاحب بار ثبت شده است؛ حذف عادی مجاز نیست.")
            owners = sorted({str(value) for value in (owner_party_ids or ()) if str(value or "").strip()})
            if owners and not allow_settled_chain_purge:
                owner_check = self.can_revise_owner_commissions(owners)
                if not owner_check.get("allowed"):
                    raise AccountingValidationError(owner_check.get("reason") or "وضعیت پرداخت صاحبان بار مانع حذف است.")
        linked, unexpected = self._invoice_removal_linked_journals(
            document_type, document_id, valuation_event_keys, related_line_ids)
        if unexpected:
            row = unexpected[0]
            raise AccountingValidationError(
                "یک سند حسابداری وابسته خارج از گردش معمول پیدا شد ({}، نوع {}). برای جلوگیری از مغایرت، ابتدا آن را بررسی کنید.".format(
                    row.get("journal_no") or row.get("id") or "—", row.get("source_type") or "نامشخص"))
        today = date.today().isoformat()
        self._assert_period_open(today)
        for row in linked:
            self._assert_period_open(row.get("gregorian_date"))
        if document_type == "sales_invoice":
            state = self.database.connection.execute(
                "SELECT store_sales_minor,commission_revenue_minor,customer_freight_minor,output_vat_minor "
                "FROM accounting_sales_classification_state WHERE invoice_id=?", (document_id,),
            ).fetchone()
            if state and any(int(state[key] or 0) for key in (
                    "store_sales_minor", "commission_revenue_minor", "customer_freight_minor", "output_vat_minor")):
                if not any(row.get("source_module") == "sales" and row.get("source_type") == "sales_revenue_classification"
                           for row in linked):
                    raise AccountingValidationError(
                        "وضعیت تفکیک درآمد این فاکتور با سند فعال دفترکل سازگار نیست؛ ابتدا همگام‌سازی دفترکل را انجام دهید.")
        return {"allowed": True, "cash_allocated_minor": cash_amount,
                "advance_applied_minor": advance_amount,
                "active_journal_ids": [str(row["id"]) for row in linked]}

    def reverse_unpaid_invoice_journals(self, document_type, document_id, document_no,
                                        valuation_event_keys, related_line_ids, actor_user_id, reason,
                                        owner_party_ids=(), commission_entry_ids=(),
                                        allow_settled_chain_purge=False):
        """Append balanced journal reversals; settlement bypass is restricted to owner chain purge."""
        check = self.check_invoice_removal(
            document_type, document_id, valuation_event_keys=valuation_event_keys,
            related_line_ids=related_line_ids, owner_party_ids=owner_party_ids,
            commission_entry_ids=commission_entry_ids,
            allow_settled_chain_purge=allow_settled_chain_purge, actor_user_id=actor_user_id)
        if not check.get("allowed"):
            raise AccountingValidationError("حذف فاکتور از نظر دفترکل مجاز نیست.")
        linked, unexpected = self._invoice_removal_linked_journals(
            document_type, document_id, valuation_event_keys, related_line_ids)
        if unexpected:
            raise AccountingValidationError("سند حسابداری وابستهٔ ناشناخته وجود دارد؛ حذف متوقف شد.")
        if not linked:
            source = self.database.connection.execute(
                "SELECT original_amount_minor FROM accounting_source_documents WHERE document_type=? AND document_id=?",
                (str(document_type), str(document_id)),
            ).fetchone()
            if source and int(source["original_amount_minor"] or 0) != 0:
                # No active journal is okay only if all matching historical journals
                # have already been reversed. The helper also accepts truly unsynced invoices.
                historical = self.database.connection.execute(
                    "SELECT COUNT(*) FROM accounting_journals WHERE source_id=? AND source_module IN ('sales','purchases')",
                    (str(document_id),),
                ).fetchone()[0]
                active_any = self.database.connection.execute(
                    "SELECT 1 FROM accounting_journals j WHERE j.source_id=? AND j.status='posted' "
                    "AND NOT EXISTS(SELECT 1 FROM accounting_journals r WHERE r.reversal_of_journal_id=j.id) LIMIT 1",
                    (str(document_id),),
                ).fetchone()
                if historical and active_any:
                    raise AccountingValidationError("سند دفترکل این فاکتور نیازمند تطبیق است؛ حذف متوقف شد.")
        try:
            from rasme_kasebi_persian.core.jalali import gregorian_to_jalali
            today_date = date.today()
            jalali_parts = gregorian_to_jalali(today_date)
            jalali_today = "{:04d}/{:02d}/{:02d}".format(*jalali_parts)
            gregorian_today = today_date.isoformat()
        except Exception as exc:
            raise AccountingValidationError("تاریخ ثبت سند اصلاحی قابل محاسبه نیست: {}".format(exc))
        reversals = []
        with self.database.transaction() as conn:
            # Re-evaluate the exact candidate set under the write lock to remain safe
            # if another process has posted a payment or reversed a journal meanwhile.
            linked, unexpected = self._invoice_removal_linked_journals(
                document_type, document_id, valuation_event_keys, related_line_ids)
            if unexpected:
                raise AccountingValidationError("در حین عملیات، یک وابستگی حسابداری جدید شناسایی شد؛ حذف متوقف شد.")
            for row in linked:
                original = self.get_journal(row["id"])
                if not original or original.get("status") != "posted":
                    continue
                if conn.execute("SELECT 1 FROM accounting_journals WHERE reversal_of_journal_id=? LIMIT 1",
                                (str(original["id"]),)).fetchone():
                    continue
                self._assert_period_open(original.get("gregorian_date"))
                reversal = self._create_reversal_journal_in_transaction(
                    conn, original, jalali_today, gregorian_today, reason, actor_user_id)
                if reversal:
                    reversals.append(str(reversal[0] if isinstance(reversal, (tuple, list)) else reversal.get("id") or ""))
            conn.execute("UPDATE accounting_source_documents SET original_amount_minor=0 "
                         "WHERE document_type=? AND document_id=?",
                         (str(document_type), str(document_id)))
            if str(document_type) == "sales_invoice":
                state = conn.execute(
                    "SELECT * FROM accounting_sales_classification_state WHERE invoice_id=?",
                    (str(document_id),),
                ).fetchone()
                if state:
                    conn.execute("""UPDATE accounting_sales_classification_state
                        SET store_sales_minor=0,commission_revenue_minor=0,customer_freight_minor=0,
                            output_vat_minor=0,last_journal_id=?,revision_no=revision_no+1,updated_at=?
                        WHERE invoice_id=?""",
                        (reversals[-1] if reversals else state["last_journal_id"], _now_text(), str(document_id)))
            self._audit(conn, reversals[-1] if reversals else "", "", actor_user_id,
                        "invoice.unpaid_removal_accounting_reversal", {
                            "document_type": str(document_type), "document_id": str(document_id),
                            "document_no": str(document_no or ""), "reason": str(reason or ""),
                            "reversed_journal_ids": reversals,
                        })
        return {"reversed_journal_ids": reversals, "reversed_count": len(reversals)}

    def revise_operational_invoice(self, document_type, invoice, actor_user_id, reason):
        """Reverse the original receivable/payable journal and post the new amount.

        This is deliberately limited to untouched operational invoices.  Cash
        allocations and advance applications are guarded by
        can_revise_operational_invoice before any ledger mutation.
        """
        document_type = str(document_type or "").strip()
        invoice = dict(invoice or {})
        invoice_id = str(invoice.get("id") or "").strip()
        reason = str(reason or "").strip()
        if len(reason) < 5:
            raise AccountingValidationError("علت اصلاح دفترکل باید حداقل پنج نویسه باشد.")
        amount = self._minor(invoice.get("final_amount_minor", 0))
        check = self.can_revise_operational_invoice(document_type, invoice_id, proposed_amount_minor=amount)
        if not check.get("allowed"):
            raise AccountingValidationError(check.get("reason") or "اصلاح سند مالی مجاز نیست.")
        if not check.get("registered"):
            return {"updated": False, "reason": "سند هنوز در دفترکل ثبت نشده است."}
        currency = str(invoice.get("base_currency") or "").upper()
        if currency not in CURRENCIES:
            raise AccountingValidationError("واحد پول فاکتور اصلاح‌شده معتبر نیست.")
        if not actor_user_id:
            raise AccountingValidationError("کاربر ثبت‌کننده اصلاح دفترکل مشخص نیست.")
        if not invoice.get("jalali_date") or not invoice.get("gregorian_date"):
            raise AccountingValidationError("تاریخ فاکتور اصلاح‌شده مشخص نیست.")
        try:
            datetime.strptime(str(invoice["gregorian_date"]), "%Y-%m-%d")
        except ValueError:
            raise AccountingValidationError("تاریخ میلادی فاکتور اصلاح‌شده معتبر نیست.")

        prefix = "sales:receivable-invoice:" if document_type == "sales_invoice" else "purchases:payable-invoice:"
        if document_type == "sales_invoice":
            party_id = str(invoice.get("customer_party_id") or "")
            party_name = str(invoice.get("customer_name_snapshot") or "")
            description = "اصلاح مطالبات بابت نسخه جدید فاکتور فروش {}".format(invoice.get("document_no", ""))
            source_module, source_type = "sales", "receivable_invoice_revision"
            new_lines = [
                {"account_id": "system-account-1130", "debit_minor": amount,
                 "party_id": party_id, "description": "مطالبه مشتری بابت نسخه جدید فاکتور فروش {}".format(invoice.get("document_no", "")),
                 "source_line_id": invoice_id},
                {"account_id": "system-account-2500", "credit_minor": amount,
                 "description": "مبلغ فروش در انتظار تفکیک حسابداری - نسخه اصلاحی",
                 "source_line_id": invoice_id},
            ] if amount else []
        elif document_type == "purchase_invoice":
            party_id = str(invoice.get("supplier_party_id") or "")
            party_name = str(invoice.get("supplier_name_snapshot") or "")
            description = "اصلاح بدهی تأمین‌کننده بابت نسخه جدید فاکتور خرید {}".format(invoice.get("document_no", ""))
            source_module, source_type = "purchases", "payable_invoice_revision"
            new_lines = [
                {"account_id": "system-account-1160", "debit_minor": amount,
                 "description": "خرید قطعی در انتظار طبقه‌بندی - نسخه اصلاحی", "source_line_id": invoice_id},
                {"account_id": "system-account-2100", "credit_minor": amount,
                 "party_id": party_id, "description": "بدهی تأمین‌کننده بابت نسخه جدید فاکتور {}".format(invoice.get("document_no", "")),
                 "source_line_id": invoice_id},
            ] if amount else []
        else:
            raise AccountingValidationError("نوع فاکتور برای اصلاح دفترکل معتبر نیست.")
        if not party_id or not party_name:
            raise AccountingValidationError("طرف حساب فاکتور اصلاح‌شده مشخص نیست.")
        revision_key = "{}:revision:{}:{}:{}".format(document_type, invoice_id,
            str(invoice.get("updated_at") or invoice.get("confirmed_at") or ""), amount)
        existing_revision = self.database.connection.execute(
            "SELECT id,journal_no FROM accounting_journals WHERE idempotency_key=?",
            (revision_key,),
        ).fetchone()
        if existing_revision:
            return {"updated": True, "already_applied": True,
                    "journal_no": existing_revision["journal_no"]}

        check = self.can_revise_operational_invoice(document_type, invoice_id, proposed_amount_minor=amount)
        if not check.get("allowed") or not check.get("registered"):
            raise AccountingValidationError(check.get("reason") or "وضعیت دفترکل پیش از اصلاح تغییر کرده است.")
        original_id = check.get("journal_id")
        original = self.get_journal(original_id) if original_id else None
        if original_id and (not original or original.get("status") != "posted"):
            raise AccountingValidationError("سند حسابداری اصلی دیگر قطعی نیست.")
        reversal_id = _new_id() if original else ""
        reversal_no = ""
        new_journal_id = ""
        new_journal_no = ""
        now = _now_text()
        with self.database.transaction() as conn:
            # Revalidate all live allocations under the write lock. Existing
            # receipt/payment allocations are retained; the new invoice amount must
            # still cover them and active advance applications.
            live_cash = int(conn.execute(
                """SELECT COALESCE(SUM(a.amount_minor),0)
                   FROM cash_transaction_allocations a JOIN cash_transactions t ON t.id=a.transaction_id
                   WHERE a.allocation_type=? AND a.document_id=? AND t.status='posted'""",
                (document_type, invoice_id),
            ).fetchone()[0] or 0)
            live_advances = int(conn.execute(
                """SELECT COALESCE(SUM(a.amount_minor),0)
                   FROM cash_advance_applications a JOIN accounting_journals j ON j.id=a.journal_id
                   WHERE a.document_type=? AND a.document_id=? AND j.status='posted'
                     AND NOT EXISTS(SELECT 1 FROM accounting_journals r WHERE r.reversal_of_journal_id=j.id)""",
                (document_type, invoice_id),
            ).fetchone()[0] or 0)
            if amount < live_cash + live_advances:
                raise AccountingValidationError("در فاصلهٔ ویرایش، مبلغ تخصیص‌یافته تغییر کرده است؛ مبلغ نسخهٔ جدید باید حداقل {} باشد.".format(live_cash + live_advances))
            if original:
                locked_check = conn.execute(
                    "SELECT id,status FROM accounting_journals WHERE id=?",
                    (original_id,),
                ).fetchone()
                if not locked_check or locked_check["status"] != "posted":
                    raise AccountingValidationError("وضعیت سند حسابداری هم‌زمان تغییر کرده است؛ دوباره تلاش کنید.")
                if conn.execute("SELECT 1 FROM accounting_journals WHERE reversal_of_journal_id=? LIMIT 1", (original_id,)).fetchone():
                    raise AccountingValidationError("سند اصلی قبلاً اصلاح شده است؛ فهرست فاکتورها را تازه‌سازی کنید.")
                # Build a posted reversal journal in the same transaction.
                seq = int(conn.execute("SELECT next_number FROM accounting_sequences WHERE sequence_key='journal'").fetchone()[0])
                reversal_no = "GL-{:08d}".format(seq)
                conn.execute("UPDATE accounting_sequences SET next_number=? WHERE sequence_key='journal'", (seq + 1,))
                conn.execute("""INSERT INTO accounting_journals(
                    id,journal_no,jalali_date,gregorian_date,description,source_module,source_type,
                    source_id,source_document_no_snapshot,currency_code,status,idempotency_key,
                    reversal_of_journal_id,created_at,created_by_user_id,updated_at,updated_by_user_id)
                    VALUES(?,?,?,?,?,'accounting','reversal',?,?,?,'draft',NULL,?,?,?,?,?)""",
                    (reversal_id, reversal_no, str(invoice["jalali_date"]), str(invoice["gregorian_date"]),
                     "سند اصلاحی مرتبط با فاکتور {}: {}".format(invoice.get("document_no", ""), reason),
                     original_id, original["journal_no"], original["currency_code"], original_id,
                     now, str(actor_user_id), now, str(actor_user_id)))
                inverse_lines = [{
                    "account_id": line["account_id"], "party_id": line.get("party_id"),
                    "party_name_snapshot": line.get("party_name_snapshot"),
                    "description": "اصلاح اثر ردیف: " + str(line.get("description") or ""),
                    "debit_minor": int(line.get("credit_minor") or 0),
                    "credit_minor": int(line.get("debit_minor") or 0),
                    "source_line_id": line.get("source_line_id"),
                    "consignment_id": line.get("consignment_id"),
                    "cargo_mark_snapshot": line.get("cargo_mark_snapshot"),
                } for line in original.get("lines", ())]
                self._insert_lines(conn, reversal_id, original["currency_code"], inverse_lines,
                                   allow_inactive_accounts=True, allow_inactive_parties=True)
                inv_totals = conn.execute(
                    "SELECT COALESCE(SUM(debit_minor),0) d,COALESCE(SUM(credit_minor),0) c "
                    "FROM accounting_journal_lines WHERE journal_id=?", (reversal_id,)).fetchone()
                if int(inv_totals["d"]) <= 0 or int(inv_totals["d"]) != int(inv_totals["c"]):
                    raise AccountingValidationError("سند معکوس دفترکل متوازن نیست.")
                conn.execute("UPDATE accounting_journals SET status='posted',posted_at=?,posted_by_user_id=?,updated_at=?,updated_by_user_id=? WHERE id=?",
                             (now, str(actor_user_id), now, str(actor_user_id), reversal_id))
                self._audit(conn, reversal_id, "", actor_user_id, "journal.reversal_posted",
                             {"reverses": original_id, "reason": reason, "revision_document_id": invoice_id})
            if new_lines:
                new_journal_id, new_journal_no = self._create_posted_journal_in_transaction(conn, {
                    "jalali_date": invoice["jalali_date"], "gregorian_date": invoice["gregorian_date"],
                    "description": description, "source_module": source_module, "source_type": source_type,
                    "source_id": invoice_id, "source_document_no_snapshot": invoice.get("document_no", ""),
                    "currency_code": currency, "idempotency_key": revision_key, "lines": new_lines,
                }, actor_user_id)
            conn.execute("""UPDATE accounting_source_documents SET document_no_snapshot=?,document_date=?,
                party_id=?,party_name_snapshot=?,currency_code=?,original_amount_minor=?
                WHERE document_type=? AND document_id=?""",
                (str(invoice.get("document_no") or ""), str(invoice["gregorian_date"]), party_id,
                 party_name, currency, amount, document_type, invoice_id))
            if conn.execute("SELECT changes()").fetchone()[0] != 1:
                raise AccountingValidationError("ثبت مرجع فاکتور در دفترکل برای به‌روزرسانی پیدا نشد.")
        return {"updated": True, "reversal_journal_no": reversal_no,
                "journal_no": new_journal_no, "reason": reason}

    def list_advance_applications(self, party_id="", application_type=None, limit=500):
        clauses, params = [], []
        if party_id:
            clauses.append("party_id=?")
            params.append(str(party_id))
        if application_type in ("customer_advance", "supplier_advance"):
            clauses.append("application_type=?")
            params.append(application_type)
        sql = ("SELECT x.*,CASE WHEN r.id IS NOT NULL THEN 'reversed' ELSE j.status END AS journal_status,"
               "j.journal_no AS journal_no,r.journal_no AS reversal_journal_no "
               "FROM cash_advance_applications x JOIN accounting_journals j ON j.id=x.journal_id "
               "LEFT JOIN accounting_journals r ON r.reversal_of_journal_id=j.id")
        if clauses:
            sql += " WHERE " + " AND ".join(clause.replace("party_id", "x.party_id").replace("application_type", "x.application_type") for clause in clauses)
        sql += " ORDER BY x.created_at DESC,x.id DESC LIMIT ?"
        params.append(max(1, min(int(limit), 5000)))
        return [dict(row) for row in self.database.connection.execute(sql, params).fetchall()]

    def apply_party_advance(self, application_type, party_id, document_id, amount_minor,
                            jalali_date, gregorian_date, description, actor_user_id):
        """Apply a previously received/prepaid balance to a matching party invoice.

        The historical role-specific advance accounts remain supported. New
        all-person advances are consumed from their shared control accounts
        after the historical balance, preserving audit history and continuity.
        """
        if application_type == "customer_advance":
            document_type = "sales_invoice"
            advance_account_ids = ("system-account-2300", "system-account-2310")
            control_account_id = "system-account-1130"
            required_role = "customer"
            side = "credit"
        elif application_type == "supplier_advance":
            document_type = "purchase_invoice"
            advance_account_ids = ("system-account-1170", "system-account-1190")
            control_account_id = "system-account-2100"
            required_role = "supplier"
            side = "debit"
        else:
            raise AccountingValidationError("نوع تخصیص پیش‌پرداخت معتبر نیست.")
        amount = self._minor(amount_minor)
        if amount <= 0 or not party_id or not document_id or not actor_user_id:
            raise AccountingValidationError("شخص، فاکتور، مبلغ و کاربر تخصیص باید مشخص باشند.")
        try:
            datetime.strptime(str(gregorian_date), "%Y-%m-%d")
        except ValueError:
            raise AccountingValidationError("تاریخ تخصیص معتبر نیست.")
        party = self.party_service.get_party(party_id) if self.party_service else None
        if not party or not party.get("is_active") or required_role not in party.get("roles", ()):
            raise AccountingValidationError("شخص انتخاب‌شده فعال نیست یا نقش لازم را ندارد.")
        document = self.database.connection.execute(
            "SELECT * FROM accounting_source_documents WHERE document_type=? AND document_id=?",
            (document_type, str(document_id)),
        ).fetchone()
        if not document or document["party_id"] != str(party_id):
            raise AccountingValidationError("فاکتور به این شخص تعلق ندارد یا هنوز در دفتر مالی ثبت نشده است.")
        if not document["currency_code"] or document["currency_code"] not in CURRENCIES:
            raise AccountingValidationError("واحد پول فاکتور مبنای تخصیص معتبر نیست.")
        currency = str(document["currency_code"])

        def balances_by_account():
            return [(account_id, self.get_party_control_balance(account_id, party_id, currency))
                    for account_id in advance_account_ids]

        def consume_lines(balance_rows, requested):
            remaining = requested
            result = []
            for account_id, balance in balance_rows:
                used = min(remaining, max(0, int(balance)))
                if used:
                    line = {"account_id": account_id,
                            "party_id": party_id,
                            "description": "مصرف پیش‌دریافت/پیش‌پرداخت شخص"}
                    line["debit_minor" if side == "credit" else "credit_minor"] = used
                    result.append(line)
                    remaining -= used
                if remaining <= 0:
                    break
            if remaining:
                raise AccountingValidationError("مانده پیش‌دریافت/پیش‌پرداخت شخص برای این مبلغ کافی نیست.")
            return result

        advance_balances = balances_by_account()
        advance_balance = sum(value for _account_id, value in advance_balances)
        open_amount = self.get_open_document_balance(document_type, document_id, currency)
        if amount > advance_balance:
            raise AccountingValidationError("مبلغ تخصیص از مانده پیش‌دریافت/پیش‌پرداخت بیشتر است.")
        if amount > open_amount:
            raise AccountingValidationError("مبلغ تخصیص از مانده باز فاکتور بیشتر است.")

        advance_lines = consume_lines(advance_balances, amount)
        if side == "credit":
            lines = advance_lines + [
                {"account_id": control_account_id, "credit_minor": amount, "party_id": party_id,
                 "description": "تخصیص پیش‌دریافت به فاکتور {}".format(document["document_no_snapshot"]),
                 "source_line_id": document_id},
            ]
        else:
            lines = [
                {"account_id": control_account_id, "debit_minor": amount, "party_id": party_id,
                 "description": "تخصیص پیش‌پرداخت به فاکتور {}".format(document["document_no_snapshot"]),
                 "source_line_id": document_id},
            ] + advance_lines

        application_id = _new_id()
        now = _now_text()
        with self.database.transaction() as conn:
            # Revalidate under the write lock to prevent parallel over-allocation.
            advance_balances = balances_by_account()
            current_advance = sum(value for _account_id, value in advance_balances)
            open_amount = self.get_open_document_balance(document_type, document_id, currency)
            if amount > current_advance or amount > open_amount:
                raise AccountingValidationError("مانده پیش‌پرداخت یا فاکتور هم‌زمان تغییر کرده است؛ فهرست را تازه‌سازی کنید.")
            advance_lines = consume_lines(advance_balances, amount)
            if side == "credit":
                lines = advance_lines + [
                    {"account_id": control_account_id, "credit_minor": amount, "party_id": party_id,
                     "description": "تخصیص پیش‌دریافت به فاکتور {}".format(document["document_no_snapshot"]),
                     "source_line_id": document_id},
                ]
            else:
                lines = [
                    {"account_id": control_account_id, "debit_minor": amount, "party_id": party_id,
                     "description": "تخصیص پیش‌پرداخت به فاکتور {}".format(document["document_no_snapshot"]),
                     "source_line_id": document_id},
                ] + advance_lines
            journal_id, _journal_no = self._create_posted_journal_in_transaction(conn, {
                "jalali_date": jalali_date, "gregorian_date": gregorian_date,
                "description": description.strip() or "تخصیص پیش‌دریافت/پیش‌پرداخت",
                "source_module": "cashbank", "source_type": "advance_application",
                "source_id": application_id, "source_document_no_snapshot": document["document_no_snapshot"],
                "currency_code": currency,
                "idempotency_key": "cash-advance-application:{}".format(application_id),
                "lines": lines,
            }, actor_user_id)
            conn.execute("""INSERT INTO cash_advance_applications(
                id,application_type,party_id,party_name_snapshot,document_type,document_id,
                document_no_snapshot,amount_minor,currency_code,journal_id,created_at,created_by_user_id)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (application_id, application_type, str(party_id), party["display_name"], document_type,
                 str(document_id), document["document_no_snapshot"], amount, currency,
                 journal_id, now, str(actor_user_id)))
            self._audit(conn, journal_id, "", actor_user_id, "cash_advance.applied",
                         {"application_id": application_id, "party_id": party_id,
                          "document_id": document_id, "amount_minor": amount})
        return dict(self.database.connection.execute(
            "SELECT * FROM cash_advance_applications WHERE id=?", (application_id,)).fetchone())

    def get_document_position(self, document_type, document_id, currency):
        """Return positive open balance and opposite-side credit separately for an invoice."""
        if currency not in CURRENCIES:
            raise AccountingValidationError("واحد پول سند معتبر نیست.")
        if document_type == "sales_invoice":
            account_id, side = "system-account-1130", "debit"
        elif document_type == "purchase_invoice":
            account_id, side = "system-account-2100", "credit"
        else:
            raise AccountingValidationError("نوع سند برای تخصیص وجه معتبر نیست.")
        source = self.database.connection.execute(
            "SELECT party_id,currency_code FROM accounting_source_documents WHERE document_type=? AND document_id=?",
            (document_type, str(document_id)),
        ).fetchone()
        if not source:
            raise AccountingValidationError("سند مبنا در دفتر مالی ثبت نشده است؛ ابتدا اسناد عملیاتی را همگام کنید.")
        if str(source["currency_code"]) != str(currency):
            raise AccountingValidationError("واحد پول تخصیص با واحد پول فاکتور یکسان نیست.")
        row = self.database.connection.execute(
            "SELECT COALESCE(SUM(l.debit_minor),0) d,COALESCE(SUM(l.credit_minor),0) c "
            "FROM accounting_journal_lines l JOIN accounting_journals j ON j.id=l.journal_id "
            "WHERE l.account_id=? AND l.source_line_id=? AND j.currency_code=? AND j.status='posted'",
            (account_id, str(document_id), currency),
        ).fetchone()
        signed = int(row["d"]) - int(row["c"])
        if side == "credit":
            signed = -signed
        return {
            "document_type": document_type,
            "document_id": str(document_id),
            "party_id": str(source["party_id"]),
            "currency_code": currency,
            "open_balance_minor": max(0, signed),
            "credit_balance_minor": max(0, -signed),
        }

    def get_open_document_balance(self, document_type, document_id, currency):
        return int(self.get_document_position(document_type, document_id, currency)["open_balance_minor"])

    def get_open_document_balances(self, document_type, document_ids, currency):
        """Return open balances for many invoices using grouped ledger queries.

        Monetary amounts stay integer minor units.  This avoids a per-invoice
        round trip when the dashboard calculates total customer/supplier balances.
        """
        if currency not in CURRENCIES:
            raise AccountingValidationError("واحد پول سند معتبر نیست.")
        if document_type == "sales_invoice":
            account_id = "system-account-1130"
            invert_sign = False
        elif document_type == "purchase_invoice":
            account_id = "system-account-2100"
            invert_sign = True
        else:
            raise AccountingValidationError("نوع سند برای تخصیص وجه معتبر نیست.")

        ids = list(dict.fromkeys(str(value) for value in (document_ids or ()) if str(value or "").strip()))
        if not ids:
            return {}
        result = {document_id: 0 for document_id in ids}
        # Keep parameter counts below SQLite's traditional 999-variable limit.
        chunk_size = 400
        for offset in range(0, len(ids), chunk_size):
            chunk = ids[offset:offset + chunk_size]
            placeholders = ",".join("?" for _ in chunk)
            sources = self.database.connection.execute(
                """SELECT document_id,currency_code FROM accounting_source_documents
                   WHERE document_type=? AND document_id IN ({})""".format(placeholders),
                [document_type] + chunk,
            ).fetchall()
            source_currencies = {str(row["document_id"]): str(row["currency_code"]) for row in sources}
            missing = [document_id for document_id in chunk if document_id not in source_currencies]
            if missing:
                raise AccountingValidationError("یک یا چند فاکتور در دفتر مالی ثبت نشده‌اند؛ ابتدا اسناد عملیاتی را همگام کنید.")
            mismatched = [document_id for document_id in chunk if source_currencies[document_id] != str(currency)]
            if mismatched:
                raise AccountingValidationError("واحد پول تخصیص با واحد پول یک یا چند فاکتور یکسان نیست.")

            rows = self.database.connection.execute(
                """SELECT l.source_line_id,
                          COALESCE(SUM(l.debit_minor),0) AS debit_total,
                          COALESCE(SUM(l.credit_minor),0) AS credit_total
                   FROM accounting_journal_lines l
                   JOIN accounting_journals j ON j.id=l.journal_id
                   WHERE l.account_id=? AND l.source_line_id IN ({})
                     AND j.currency_code=? AND j.status='posted'
                   GROUP BY l.source_line_id""".format(placeholders),
                [account_id] + chunk + [str(currency)],
            ).fetchall()
            for row in rows:
                signed = int(row["debit_total"] or 0) - int(row["credit_total"] or 0)
                if invert_sign:
                    signed = -signed
                result[str(row["source_line_id"])] = max(0, signed)
        return result

    def get_document_financial_history(self, document_type, document_id, currency=None):
        """Return the complete financial chain for one confirmed sales/purchase invoice.

        The result joins operational invoice identity to cash allocations, prior
        advance applications and every posted journal touching the invoice. It
        intentionally keeps corrected/reversed transactions visible as history.
        """
        if document_type not in ("sales_invoice", "purchase_invoice"):
            raise AccountingValidationError("نوع فاکتور برای مشاهده گردش مالی معتبر نیست.")
        document_id = str(document_id or "").strip()
        if not document_id:
            raise AccountingValidationError("شناسه فاکتور برای مشاهده گردش مالی الزامی است.")
        source = self.database.connection.execute(
            "SELECT * FROM accounting_source_documents WHERE document_type=? AND document_id=?",
            (document_type, document_id),
        ).fetchone()
        if not source:
            raise AccountingValidationError("فاکتور در دفتر مالی پیدا نشد؛ ابتدا همگام‌سازی اسناد را انجام دهید.")
        source = dict(source)
        currency = str(currency or source["currency_code"]).upper()
        if currency != str(source["currency_code"]):
            raise AccountingValidationError("واحد پول درخواستی با واحد پول فاکتور یکسان نیست.")
        position = self.get_document_position(document_type, document_id, currency)
        allocations = [dict(row) for row in self.database.connection.execute(
            """SELECT a.*,t.transaction_no,t.transaction_type,t.transaction_date,t.jalali_date,
                      t.party_name_snapshot AS transaction_party_name,t.status AS transaction_status,
                      t.method_code,t.reference_no,t.description AS transaction_description,
                      t.expense_account_id,t.created_at AS transaction_created_at,
                      t.created_by_user_id AS transaction_created_by_user_id,
                      ea.account_name AS transaction_expense_account_title,
                      j.journal_no,r.journal_no AS correction_journal_no,
                      CASE WHEN EXISTS(SELECT 1 FROM cash_transaction_lifecycle_events e WHERE e.transaction_id=t.id)
                           THEN (SELECT e.event_type FROM cash_transaction_lifecycle_events e
                                 WHERE e.transaction_id=t.id ORDER BY e.occurred_at DESC,e.id DESC LIMIT 1)
                           ELSE (SELECT e.event_type FROM cash_transaction_lifecycle_events e
                                 WHERE e.replacement_transaction_id=t.id ORDER BY e.occurred_at DESC,e.id DESC LIMIT 1)
                      END AS lifecycle_event_type,
                      CASE WHEN EXISTS(SELECT 1 FROM cash_transaction_lifecycle_events e WHERE e.transaction_id=t.id)
                           THEN t.id
                           ELSE (SELECT e.transaction_id FROM cash_transaction_lifecycle_events e
                                 WHERE e.replacement_transaction_id=t.id ORDER BY e.occurred_at DESC,e.id DESC LIMIT 1)
                      END AS lifecycle_source_transaction_id,
                      CASE WHEN EXISTS(SELECT 1 FROM cash_transaction_lifecycle_events e WHERE e.transaction_id=t.id)
                           THEN (SELECT e.replacement_transaction_id FROM cash_transaction_lifecycle_events e
                                 WHERE e.transaction_id=t.id ORDER BY e.occurred_at DESC,e.id DESC LIMIT 1)
                           ELSE t.id
                      END AS lifecycle_replacement_transaction_id
               FROM cash_transaction_allocations a
               JOIN cash_transactions t ON t.id=a.transaction_id
               LEFT JOIN chart_of_accounts ea ON ea.id=t.expense_account_id
               JOIN accounting_journals j ON j.id=t.journal_id
               LEFT JOIN accounting_journals r ON r.id=t.reversal_journal_id
               WHERE a.allocation_type=? AND a.document_id=?
               ORDER BY t.transaction_date DESC,t.created_at DESC,t.transaction_no DESC""",
            (document_type, document_id),
        ).fetchall()]
        advances = [dict(row) for row in self.database.connection.execute(
            """SELECT a.*,j.journal_no,j.gregorian_date,j.jalali_date,j.status AS journal_status,
                      j.description AS journal_description
               FROM cash_advance_applications a
               JOIN accounting_journals j ON j.id=a.journal_id
               WHERE a.document_type=? AND a.document_id=?
               ORDER BY a.created_at DESC""",
            (document_type, document_id),
        ).fetchall()]
        journal_ids = [row[0] for row in self.database.connection.execute(
            """SELECT DISTINCT j.id
               FROM accounting_journals j
               LEFT JOIN accounting_journal_lines l ON l.journal_id=j.id
               WHERE j.status='posted' AND (j.source_id=? OR l.source_line_id=?)
               ORDER BY j.gregorian_date DESC,j.created_at DESC""",
            (document_id, document_id),
        ).fetchall()]
        journals = [self.get_journal(journal_id) for journal_id in journal_ids]
        return {
            "document": source,
            "position": position,
            "cash_allocations": allocations,
            "advance_applications": advances,
            "journals": [item for item in journals if item],
        }

    def record_bank_cashbox_movement(self, payload, actor_user_id):
        """Post a balanced transfer between one bank account and one cashbox.

        A deposit moves value from a cashbox into a bank account; a withdrawal
        moves value from a bank account into a cashbox. No income/expense or
        party balance is fabricated by this operation.
        """
        data = dict(payload or {})
        source_id = str(data.get("source_account_id") or "").strip()
        destination_id = str(data.get("destination_account_id") or "").strip()
        amount = self._minor(data.get("amount_minor"))
        currency = str(data.get("currency_code") or "").upper()
        gregorian_date = str(data.get("gregorian_date") or "").strip()
        jalali_date = str(data.get("jalali_date") or "").strip()
        description = str(data.get("description") or "").strip()
        reference_no = str(data.get("reference_no") or "").strip()[:100]
        idempotency_key = str(data.get("idempotency_key") or "").strip()
        if not actor_user_id or not idempotency_key:
            raise AccountingValidationError("کاربر ثبت‌کننده و شناسه جلوگیری از ثبت تکراری الزامی است.")
        if not source_id or not destination_id or source_id == destination_id:
            raise AccountingValidationError("حساب مبدأ و مقصد باید متفاوت باشند.")
        if amount <= 0 or currency not in CURRENCIES:
            raise AccountingValidationError("مبلغ یا واحد پول عملیات معتبر نیست.")
        if not jalali_date or not description:
            raise AccountingValidationError("تاریخ شمسی و شرح عملیات الزامی است.")
        try:
            datetime.strptime(gregorian_date, "%Y-%m-%d")
        except ValueError:
            raise AccountingValidationError("تاریخ میلادی عملیات معتبر نیست.")
        if self.financial_setup_service is None:
            raise AccountingValidationError("تنظیمات صندوق‌ها و حساب‌های بانکی در دسترس نیست.")
        settings = self.financial_setup_service.get_settings() or {}
        base_currency = str(settings.get("base_currency") or "").upper()
        if base_currency and currency != base_currency:
            raise AccountingValidationError("واحد پول عملیات باید با واحد پول پایه صندوق‌ها و بانک‌ها یکسان باشد.")
        active = {str(x.get("id")): x for x in self.financial_setup_service.get_accounts(active_only=True)}
        source, destination = active.get(source_id), active.get(destination_id)
        if not source or not destination:
            raise AccountingValidationError("حساب مبدأ یا مقصد فعال نیست.")
        kinds = {str(source.get("account_kind")), str(destination.get("account_kind"))}
        if kinds != {"bank", "cashbox"}:
            raise AccountingValidationError("این عملیات فقط بین یک حساب بانکی و یک صندوق مجاز است.")
        with self.database.transaction() as conn:
            existing = conn.execute(
                "SELECT * FROM accounting_journals WHERE idempotency_key=?", (idempotency_key,)
            ).fetchone()
            if existing:
                journal = dict(existing)
                if journal.get("source_type") != "bank_cashbox_movement":
                    raise AccountingValidationError("شناسه جلوگیری از ثبت تکراری برای عملیات دیگری استفاده شده است.")
                lines = conn.execute(
                    "SELECT account_id,debit_minor,credit_minor FROM accounting_journal_lines WHERE journal_id=? ORDER BY line_no",
                    (journal["id"],),
                ).fetchall()
                expected = sorted([(source_id, 0, amount), (destination_id, amount, 0)])
                actual = []
                for line in lines:
                    link = conn.execute("SELECT financial_account_id FROM financial_account_ledger_links WHERE ledger_account_id=?",
                                        (line["account_id"],)).fetchone()
                    actual.append((str(link[0]) if link else "", int(line["debit_minor"]), int(line["credit_minor"])))
                if sorted(actual) != expected or str(journal["description"] or "") != description or str(journal["gregorian_date"] or "") != gregorian_date:
                    # Journal rows are immutable; refuse to reuse a key with a different payload.
                    raise AccountingValidationError("شناسه جلوگیری از ثبت تکراری قبلاً برای عملیات دیگری استفاده شده است.")
                return {"id": journal["id"], "journal_id": journal["id"],
                        "journal_no": journal["journal_no"], "movement_no": journal["source_document_no_snapshot"],
                        "duplicate": True}
            links = {}
            for account_id in (source_id, destination_id):
                row = conn.execute(
                    "SELECT l.*,a.is_active,a.is_postable,a.normal_side FROM financial_account_ledger_links l "
                    "JOIN chart_of_accounts a ON a.id=l.ledger_account_id WHERE l.financial_account_id=?",
                    (account_id,),
                ).fetchone()
                if not row or not row["is_active"] or not row["is_postable"] or row["normal_side"] != "debit":
                    raise AccountingValidationError("هر دو حساب باید به دفترکل متصل و قابل ثبت باشند.")
                links[account_id] = dict(row)
            source_balance = self.get_account_balance(links[source_id]["ledger_account_id"], currency)["normal_balance_minor"]
            if int(source_balance) < amount:
                raise AccountingValidationError("موجودی حساب مبدأ برای انجام عملیات کافی نیست.")
            movement_id = _new_id()
            movement_no = "BC-" + movement_id.replace("-", "")[:10].upper()
            source_title = str(links[source_id]["financial_account_title_snapshot"] or source.get("title") or "حساب مبدأ")
            destination_title = str(links[destination_id]["financial_account_title_snapshot"] or destination.get("title") or "حساب مقصد")
            journal_id, journal_no = self._create_posted_journal_in_transaction(conn, {
                "jalali_date": jalali_date, "gregorian_date": gregorian_date,
                "description": description, "source_module": "cashbank",
                "source_type": "bank_cashbox_movement", "source_id": movement_id,
                "source_document_no_snapshot": movement_no, "currency_code": currency,
                "idempotency_key": idempotency_key,
                "lines": [
                    {"account_id": links[destination_id]["ledger_account_id"],
                     "debit_minor": amount, "credit_minor": 0,
                     "description": "ورود وجه به {} از {} | {}".format(destination_title, source_title, reference_no)},
                    {"account_id": links[source_id]["ledger_account_id"],
                     "debit_minor": 0, "credit_minor": amount,
                     "description": "خروج وجه از {} به {} | {}".format(source_title, destination_title, reference_no)},
                ],
            }, actor_user_id)
            self._audit(conn, journal_id, links[source_id]["ledger_account_id"], actor_user_id,
                        "bank.cashbox_movement.created", {
                            "movement_no": movement_no, "source_account_id": source_id,
                            "destination_account_id": destination_id, "amount_minor": amount,
                            "currency_code": currency, "reference_no": reference_no,
                        })
        return {"id": movement_id, "journal_id": journal_id,
                "journal_no": journal_no, "movement_no": movement_no, "duplicate": False}

    def record_internal_bank_transfer(self, payload, actor_user_id):
        """Record an internal transfer between two active bank accounts.

        This creates one balanced journal: debit destination bank, credit source
        bank. The source balance is rechecked under BEGIN IMMEDIATE so concurrent
        operations cannot make the bank balance negative.
        """
        data = dict(payload or {})
        source_id = str(data.get("source_bank_account_id") or "").strip()
        destination_id = str(data.get("destination_bank_account_id") or "").strip()
        amount = self._minor(data.get("amount_minor"))
        currency = str(data.get("currency_code") or "").upper()
        gregorian_date = str(data.get("gregorian_date") or "").strip()
        jalali_date = str(data.get("jalali_date") or "").strip()
        description = str(data.get("description") or "").strip()
        reference_no = str(data.get("reference_no") or "").strip()[:100]
        idempotency_key = str(data.get("idempotency_key") or "").strip()
        if not actor_user_id:
            raise AccountingValidationError("کاربر ثبت‌کننده انتقال بانکی مشخص نیست.")
        if not source_id or not destination_id or source_id == destination_id:
            raise AccountingValidationError("حساب مبدأ و مقصد باید دو حساب بانکی متفاوت باشند.")
        if amount <= 0:
            raise AccountingValidationError("مبلغ انتقال باید بیشتر از صفر باشد.")
        if currency not in CURRENCIES:
            raise AccountingValidationError("واحد پول انتقال معتبر نیست.")
        if not jalali_date or not description or not idempotency_key:
            raise AccountingValidationError("تاریخ، شرح و شناسه جلوگیری از ثبت تکراری الزامی است.")
        _validated_accounting_dates(jalali_date, gregorian_date)
        self._assert_period_open(gregorian_date)

        if self.financial_setup_service is None:
            raise AccountingValidationError("تنظیمات حساب‌های بانکی در دسترس نیست.")
        settings = self.financial_setup_service.get_settings() or {}
        base_currency = str(settings.get("base_currency") or "").upper()
        if base_currency and currency != base_currency:
            raise AccountingValidationError("واحد پول انتقال باید با واحد پول پایه حساب‌های بانکی یکسان باشد.")
        active_accounts = {str(item.get("id")): item for item in
                           self.financial_setup_service.get_accounts(active_only=True)}
        source_account = active_accounts.get(source_id)
        destination_account = active_accounts.get(destination_id)
        if not source_account or not destination_account:
            raise AccountingValidationError("حساب مبدأ یا مقصد فعال نیست یا در تنظیمات مالی تعریف نشده است.")
        if (str(source_account.get("account_kind")) != "bank"
                or str(destination_account.get("account_kind")) != "bank"):
            raise AccountingValidationError("انتقال داخلی فقط بین دو حساب بانکی تعریف‌شده مجاز است.")

        def _existing_by_key(conn):
            row = conn.execute(
                "SELECT * FROM bank_transfer_records WHERE idempotency_key=?", (idempotency_key,)
            ).fetchone()
            if not row:
                return None
            current = dict(row)
            signature = (
                current["source_bank_account_id"], current["destination_bank_account_id"],
                int(current["amount_minor"]), current["currency_code"], current["transfer_date"],
                current["jalali_date"], current["reference_no"], current["description"],
            )
            requested = (source_id, destination_id, amount, currency, gregorian_date,
                         jalali_date, reference_no, description)
            if signature != requested:
                raise AccountingValidationError("شناسه جلوگیری از ثبت تکراری برای انتقال دیگری استفاده شده است.")
            return current

        with self.database.transaction() as conn:
            existing = _existing_by_key(conn)
            if existing:
                result = dict(existing)
                result["journal"] = self.get_journal(existing["journal_id"])
                return result

            links = {}
            for account_id in (source_id, destination_id):
                row = conn.execute(
                    "SELECT l.*,a.is_active,a.is_postable,a.normal_side "
                    "FROM financial_account_ledger_links l "
                    "JOIN chart_of_accounts a ON a.id=l.ledger_account_id "
                    "WHERE l.financial_account_id=? AND l.financial_account_kind='bank'",
                    (account_id,),
                ).fetchone()
                if not row or not row["is_active"] or not row["is_postable"] or row["normal_side"] != "debit":
                    raise AccountingValidationError("یکی از حساب‌های بانکی به دفترکل متصل و قابل ثبت نیست.")
                links[account_id] = dict(row)

            source_balance = self.get_account_balance(
                links[source_id]["ledger_account_id"], currency,
            )["normal_balance_minor"]
            if int(source_balance) < amount:
                raise AccountingValidationError("موجودی حساب بانکی مبدأ برای انجام انتقال کافی نیست.")

            sequence_row = conn.execute(
                "SELECT next_number FROM accounting_sequences WHERE sequence_key='bank_transfer'"
            ).fetchone()
            if not sequence_row:
                raise AccountingValidationError("شمارنده اسناد انتقال بانکی آماده نیست؛ برنامه را به‌روزرسانی کنید.")
            sequence = int(sequence_row[0])
            conn.execute("UPDATE accounting_sequences SET next_number=? WHERE sequence_key='bank_transfer'",
                         (sequence + 1,))
            transfer_no = "BT-{:08d}".format(sequence)
            transfer_id = _new_id()
            source_title = str(links[source_id]["financial_account_title_snapshot"] or source_account.get("title") or "بانک مبدأ")
            destination_title = str(links[destination_id]["financial_account_title_snapshot"] or destination_account.get("title") or "بانک مقصد")
            journal_payload = {
                "jalali_date": jalali_date,
                "gregorian_date": gregorian_date,
                "description": description,
                "source_module": "cashbank",
                "source_type": "bank_internal_transfer",
                "source_id": transfer_id,
                "source_document_no_snapshot": transfer_no,
                "currency_code": currency,
                "idempotency_key": idempotency_key,
                "lines": [
                    {"account_id": links[destination_id]["ledger_account_id"],
                     "debit_minor": amount, "credit_minor": 0,
                     "description": "ورود وجه از {} به حساب {}".format(source_title, destination_title)},
                    {"account_id": links[source_id]["ledger_account_id"],
                     "debit_minor": 0, "credit_minor": amount,
                     "description": "انتقال وجه از حساب {} به {}".format(source_title, destination_title)},
                ],
            }
            journal_id, journal_no = self._create_posted_journal_in_transaction(
                conn, journal_payload, actor_user_id,
            )
            now = _now_text()
            conn.execute("""INSERT INTO bank_transfer_records(
                id,transfer_no,source_bank_account_id,destination_bank_account_id,
                amount_minor,currency_code,transfer_date,jalali_date,reference_no,
                description,journal_id,idempotency_key,created_at,created_by_user_id
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
                transfer_id, transfer_no, source_id, destination_id, amount, currency,
                gregorian_date, jalali_date, reference_no, description, journal_id,
                idempotency_key, now, str(actor_user_id),
            ))
            self._audit(conn, journal_id, links[source_id]["ledger_account_id"], actor_user_id,
                        "bank.internal_transfer.created", {
                            "transfer_no": transfer_no, "source_bank_account_id": source_id,
                            "destination_bank_account_id": destination_id, "amount_minor": amount,
                            "currency_code": currency, "reference_no": reference_no,
                        })
        result = dict(self.database.connection.execute(
            "SELECT * FROM bank_transfer_records WHERE id=?", (transfer_id,)
        ).fetchone())
        result["journal_no"] = journal_no
        result["journal"] = self.get_journal(journal_id)
        return result

    def list_bank_transfers(self, start_date=None, end_date=None, account_id=""):
        clauses, params = [], []
        if start_date:
            clauses.append("transfer_date>=?")
            params.append(str(start_date))
        if end_date:
            clauses.append("transfer_date<=?")
            params.append(str(end_date))
        if account_id:
            clauses.append("(source_bank_account_id=? OR destination_bank_account_id=?)")
            params.extend((str(account_id), str(account_id)))
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        rows = self.database.connection.execute(
            "SELECT * FROM bank_transfer_records" + where + " ORDER BY transfer_date DESC,created_at DESC",
            params,
        ).fetchall()
        return [dict(row) for row in rows]

    def create_posted_manual_journal(self, payload, actor_user_id):
        """Create a balanced, posted manual adjustment atomically.

        Manual journals are separate from real cash receipts/payments. Optional
        source context links the journal to an invoice, party or consignment.
        """
        data = self._prepare_manual_journal_payload(payload)
        self._validate_manual_journal_header(data, actor_user_id)
        self._assert_period_open(data.get("gregorian_date"))
        source_module = data["source_module"]
        source_type = data["source_type"]
        source_id = data["source_id"]
        with self.database.transaction() as conn:
            journal_id, _journal_no = self._create_posted_journal_in_transaction(
                conn, data, actor_user_id,
            )
            self._audit(conn, journal_id, "", actor_user_id, "journal.manual_adjustment_posted",
                        {"source_module": source_module, "source_type": source_type,
                         "source_id": source_id})
        return self.get_journal(journal_id)

    def _create_reversal_journal_in_transaction(self, conn, original, jalali_date,
                                                gregorian_date, reason, actor_user_id):
        """Create and post the exact inverse of a journal inside an existing transaction."""
        duplicate = conn.execute(
            "SELECT journal_no FROM accounting_journals WHERE reversal_of_journal_id=?",
            (str(original["id"]),),
        ).fetchone()
        if duplicate:
            raise AccountingValidationError("برای این سند قبلاً سند اصلاحی ثبت شده است.")
        seq = int(conn.execute(
            "SELECT next_number FROM accounting_sequences WHERE sequence_key='journal'").fetchone()[0])
        reversal_id = _new_id()
        journal_no = "GL-{:08d}".format(seq)
        conn.execute("UPDATE accounting_sequences SET next_number=? WHERE sequence_key='journal'", (seq + 1,))
        now = _now_text()
        conn.execute("""INSERT INTO accounting_journals(
            id,journal_no,jalali_date,gregorian_date,description,source_module,source_type,
            source_id,source_document_no_snapshot,currency_code,status,idempotency_key,
            reversal_of_journal_id,created_at,created_by_user_id,updated_at,updated_by_user_id)
            VALUES(?,?,?,?,?,'accounting','reversal',?,?,?,'draft',NULL,?,?,?,?,?)""",
            (reversal_id, journal_no, str(jalali_date), str(gregorian_date),
             "سند اصلاحی مرتبط با سند {}: {}".format(original["journal_no"], str(reason).strip()),
             str(original["id"]), original["journal_no"], original["currency_code"], str(original["id"]),
             now, str(actor_user_id), now, str(actor_user_id)))
        inverse_lines = []
        for line in original["lines"]:
            inverse_lines.append({
                "account_id": line["account_id"], "party_id": line["party_id"],
                "party_name_snapshot": line["party_name_snapshot"],
                "description": "اصلاح اثر ردیف: " + line["description"],
                "debit_minor": int(line["credit_minor"]),
                "credit_minor": int(line["debit_minor"]),
                "source_line_id": line["source_line_id"], "consignment_id": line["consignment_id"],
                "cargo_mark_snapshot": line["cargo_mark_snapshot"],
            })
        self._insert_lines(
            conn, reversal_id, original["currency_code"], inverse_lines,
            allow_inactive_accounts=True, allow_inactive_parties=True,
        )
        lines = conn.execute(
            "SELECT debit_minor,credit_minor FROM accounting_journal_lines WHERE journal_id=?",
            (reversal_id,),
        ).fetchall()
        debit = sum(int(row[0]) for row in lines)
        credit = sum(int(row[1]) for row in lines)
        if debit != credit or debit <= 0:
            raise AccountingValidationError("سند اصلاحی از نظر جمع بدهکار و بستانکار متوازن نیست.")
        conn.execute(
            "UPDATE accounting_journals SET status='posted',posted_at=?,posted_by_user_id=?,"
            "updated_at=?,updated_by_user_id=? WHERE id=?",
            (now, str(actor_user_id), now, str(actor_user_id), reversal_id),
        )
        self._audit(conn, reversal_id, "", actor_user_id, "journal.reversal_posted",
                    {"reverses": original["id"], "reason": str(reason).strip(),
                     "debit_minor": debit, "credit_minor": credit})
        return reversal_id, journal_no

    def revise_posted_manual_journal(self, journal_id, payload, jalali_date,
                                     gregorian_date, reason, actor_user_id):
        """Atomically reverse a posted manual adjustment and post its corrected replacement.

        Receipt/payment and cheque lifecycle entries are explicitly excluded.
        Both new journals are committed together or neither is created.
        """
        original = self.get_journal(journal_id)
        allowed_types = ("manual_adjustment", "party_adjustment", "consignment_adjustment", "invoice_adjustment")
        if not original or original.get("status") != "posted":
            raise AccountingValidationError("فقط سند قطعی قابل اصلاح است.")
        if original.get("source_type") not in allowed_types:
            raise AccountingValidationError(
                "این سند متعلق به یک عملیات خودکار است؛ برای حفظ زنجیره باید از بخش ثبت‌کنندهٔ اصلی اصلاح شود."
            )
        if not str(reason or "").strip():
            raise AccountingValidationError("علت اصلاح سند الزامی است.")
        try:
            datetime.strptime(str(gregorian_date), "%Y-%m-%d")
        except ValueError:
            raise AccountingValidationError("تاریخ اصلاح سند معتبر نیست.")
        data = self._prepare_manual_journal_payload(payload)
        self._validate_manual_journal_header(data, actor_user_id)
        original_identity = (original["source_module"], original["source_type"], original["source_id"])
        revised_identity = (data["source_module"], data["source_type"], data["source_id"])
        if original_identity != revised_identity:
            raise AccountingValidationError("مرجع اصلی سند در فرایند اصلاح قابل تغییر نیست.")
        if str(data["currency_code"]).upper() != original["currency_code"]:
            raise AccountingValidationError("واحد پول سند قطعی در فرایند اصلاح قابل تغییر نیست.")
        data["idempotency_key"] = None
        with self.database.transaction() as conn:
            current = conn.execute("SELECT status FROM accounting_journals WHERE id=?", (str(journal_id),)).fetchone()
            if not current or current["status"] != "posted":
                raise AccountingValidationError("وضعیت سند تغییر کرده است؛ فهرست را به‌روزرسانی کنید.")
            reversal_id, reversal_no = self._create_reversal_journal_in_transaction(
                conn, original, jalali_date, gregorian_date, reason, actor_user_id,
            )
            revised_id, revised_no = self._create_posted_journal_in_transaction(
                conn, data, actor_user_id,
            )
            self._audit(conn, journal_id, "", actor_user_id, "journal.revised",
                         {"reversal_journal_id": reversal_id, "reversal_journal_no": reversal_no,
                          "replacement_journal_id": revised_id, "replacement_journal_no": revised_no,
                          "reason": str(reason).strip()})
            self._audit(conn, revised_id, "", actor_user_id, "journal.replacement_for",
                         {"original_journal_id": journal_id, "original_journal_no": original["journal_no"],
                          "reversal_journal_id": reversal_id})
        return {"original": self.get_journal(journal_id),
                "reversal": self.get_journal(reversal_id),
                "replacement": self.get_journal(revised_id)}

    def get_party_control_balance(self, account_id, party_id, currency, end_date=None):
        account = self.get_account(account_id)
        if not account:
            raise AccountingValidationError("حساب تفصیلی پیدا نشد.")
        balance = self.get_account_balance(account_id, currency, end_date=end_date, party_id=party_id)
        return int(balance["normal_balance_minor"])

    def get_owner_commission_allocation_totals(self, party_id, currency, as_of_date=None):
        """Return source allocations and legacy unitemized owner payments.

        Old owner payments remain immutable and are surfaced separately so the
        UI can apply them FIFO to historical owner shares without rewriting them.
        """
        party_id = str(party_id or "")
        currency = str(currency or "").upper()
        rows = self.database.connection.execute(
            """SELECT a.commission_entry_id,COALESCE(SUM(a.amount_minor),0) AS amount_minor
               FROM cash_transaction_owner_allocations a
               JOIN cash_transactions t ON t.id=a.transaction_id
               WHERE a.party_id=? AND a.currency_code=? AND t.status='posted'
                 AND (? IS NULL OR t.transaction_date<=?)
               GROUP BY a.commission_entry_id""", (party_id, currency, as_of_date, as_of_date),
        ).fetchall()
        legacy = self.database.connection.execute(
            """SELECT COALESCE(SUM(a.amount_minor),0) AS amount_minor
               FROM cash_transaction_allocations a
               JOIN cash_transactions t ON t.id=a.transaction_id
               WHERE a.allocation_type='cargo_owner_balance' AND a.party_id=?
                 AND a.currency_code=? AND t.status='posted'
                 AND (? IS NULL OR t.transaction_date<=?)
                 AND NOT EXISTS(SELECT 1 FROM cash_transaction_owner_allocations d
                                WHERE d.transaction_id=a.transaction_id)""",
            (party_id, currency, as_of_date, as_of_date),
        ).fetchone()
        return {
            "by_commission_entry": {str(row["commission_entry_id"]): int(row["amount_minor"] or 0) for row in rows},
            "legacy_unitemized_minor": int(legacy["amount_minor"] or 0),
        }

    def get_owner_payment_activity_total(self, party_id, currency, start_date=None, end_date=None):
        """Return owner-payable allocations in a date window, including reversals.

        This reads immutable source allocations directly instead of loading a
        capped page of cash-transaction headers. Original payments are counted
        on their transaction date and reversed on the reversal journal date.
        """
        party_id = str(party_id or "")
        currency = str(currency or "").upper()
        start_text = str(start_date)[:10] if start_date else None
        end_text = str(end_date)[:10] if end_date else None
        clauses = ["t.transaction_type='payment'", "t.party_id=?"]
        params = [party_id]
        if start_text or end_text:
            date_parts = []
            original_parts = []
            reversal_parts = []
            if start_text:
                original_parts.append("t.transaction_date>=?")
                reversal_parts.append("r.gregorian_date>=?")
            if end_text:
                original_parts.append("t.transaction_date<=?")
                reversal_parts.append("r.gregorian_date<=?")
            if original_parts:
                date_parts.append("(" + " AND ".join(original_parts) + ")")
            if reversal_parts:
                date_parts.append("(" + " AND ".join(reversal_parts) + ")")
            clauses.append("(" + " OR ".join(date_parts) + ")")
            if start_text and end_text:
                params.extend([start_text, end_text, start_text, end_text])
            elif start_text:
                params.extend([start_text, start_text])
            elif end_text:
                params.extend([end_text, end_text])
        rows = self.database.connection.execute(
            """SELECT t.transaction_date,r.gregorian_date AS reversal_date,
                      CASE WHEN EXISTS(
                          SELECT 1 FROM cash_transaction_owner_allocations oa
                          WHERE oa.transaction_id=t.id
                      ) THEN COALESCE((
                          SELECT SUM(oa.amount_minor) FROM cash_transaction_owner_allocations oa
                          WHERE oa.transaction_id=t.id AND oa.party_id=? AND oa.currency_code=?
                      ),0) ELSE COALESCE((
                          SELECT SUM(la.amount_minor) FROM cash_transaction_allocations la
                          WHERE la.transaction_id=t.id AND la.allocation_type='cargo_owner_balance'
                            AND la.party_id=? AND la.currency_code=?
                      ),0) END AS allocated_minor
               FROM cash_transactions t
               LEFT JOIN accounting_journals r ON r.id=t.reversal_journal_id
               WHERE """ + " AND ".join(clauses),
            (party_id, currency, party_id, currency, *params),
        ).fetchall()
        total = 0
        for row in rows:
            amount = int(row["allocated_minor"] or 0)
            transaction_date = str(row["transaction_date"] or "")[:10]
            reversal_date = str(row["reversal_date"] or "")[:10]
            if amount <= 0:
                continue
            if transaction_date and (not start_text or transaction_date >= start_text) and (not end_text or transaction_date <= end_text):
                total += amount
            if reversal_date and (not start_text or reversal_date >= start_text) and (not end_text or reversal_date <= end_text):
                total -= amount
        return total

    @staticmethod
    def _customer_club_posting_date_pair():
        from rasme_kasebi_persian.core.jalali import gregorian_to_jalali
        today = date.today()
        jy, jm, jd = gregorian_to_jalali(today)
        return "{:04d}/{:02d}/{:02d}".format(jy, jm, jd), today.isoformat()

    def issue_customer_club_credit(self, customer_id, customer_name, amount_minor, currency,
                                   source_entry_id, actor_user_id):
        """Recognize issued loyalty purchase-credit as a customer-specific liability.

        The club JSON ledger is the issuance source; this idempotent journal mirrors
        each credit issuance into account 2320 and records its cost in account 5310.
        """
        customer_id = str(customer_id or "").strip()
        source_entry_id = str(source_entry_id or "").strip()
        currency = str(currency or "").upper()
        amount = self._minor(amount_minor)
        actor_user_id = str(actor_user_id or "").strip()
        if not customer_id or not source_entry_id or not actor_user_id or amount <= 0:
            raise AccountingValidationError("مشتری، رکورد تبدیل، مبلغ اعتبار و کاربر ثبت‌کننده باید مشخص باشند.")
        if currency not in CURRENCIES:
            raise AccountingValidationError("واحد پول اعتبار خرید باشگاه معتبر نیست.")
        party = self.party_service.get_party(customer_id) if self.party_service else None
        if not party or not party.get("is_active") or "customer" not in party.get("roles", ()):
            raise AccountingValidationError("مشتری اعتبار خرید فعال نیست یا نقش خریدار ندارد.")
        idempotency_key = "customer-club-credit-issuance:{}".format(source_entry_id)
        existing = self.database.connection.execute(
            "SELECT * FROM accounting_journals WHERE idempotency_key=?", (idempotency_key,),
        ).fetchone()
        if existing:
            existing = dict(existing)
            if (existing.get("status") != "posted" or existing.get("source_module") != "customer_club"
                    or existing.get("source_type") != "credit_issuance"
                    or str(existing.get("source_id") or "") != source_entry_id
                    or str(existing.get("currency_code") or "") != currency):
                raise AccountingValidationError("سند حسابداری متناظر با اعتبار خرید قبلاً ایجاد شده اما وضعیتش با دفتر باشگاه سازگار نیست؛ نیازمند بررسی است.")
            amount_row = self.database.connection.execute(
                "SELECT COALESCE(SUM(credit_minor),0) AS amount FROM accounting_journal_lines WHERE journal_id=? AND account_id='system-account-2320' AND party_id=?",
                (existing["id"], customer_id),
            ).fetchone()
            if int(amount_row["amount"] or 0) != amount:
                raise AccountingValidationError("مبلغ سند حسابداری اعتبار خرید با دفتر باشگاه یکسان نیست؛ ثبت دوباره متوقف شد.")
            if self.database.connection.execute(
                "SELECT 1 FROM accounting_journals WHERE reversal_of_journal_id=? LIMIT 1", (existing["id"],),
            ).fetchone():
                raise AccountingValidationError("سند اعتبار خرید قبلاً برگشت خورده است؛ برای صدور دوباره باید سابقه بررسی شود.")
            return {"journal_id": existing["id"], "journal_no": existing["journal_no"], "already_applied": True}

        jalali_date, gregorian_date = self._customer_club_posting_date_pair()
        self._assert_period_open(gregorian_date)
        with self.database.transaction() as conn:
            existing = conn.execute("SELECT * FROM accounting_journals WHERE idempotency_key=?", (idempotency_key,)).fetchone()
            if existing:
                # Another process posted the same issuance while this one waited.
                if (existing["status"] == "posted" and existing["source_module"] == "customer_club"
                        and existing["source_type"] == "credit_issuance"
                        and str(existing["source_id"] or "") == source_entry_id
                        and str(existing["currency_code"] or "") == currency):
                    amount_row = conn.execute(
                        "SELECT COALESCE(SUM(credit_minor),0) FROM accounting_journal_lines WHERE journal_id=? AND account_id='system-account-2320' AND party_id=?",
                        (existing["id"], customer_id),
                    ).fetchone()
                    if int(amount_row[0] or 0) == amount:
                        return {"journal_id": existing["id"], "journal_no": existing["journal_no"], "already_applied": True}
                raise AccountingValidationError("ثبت حسابداری اعتبار خرید هم‌زمان تغییر کرده است؛ دوباره بررسی کنید.")
            journal_id, journal_no = self._create_posted_journal_in_transaction(conn, {
                "jalali_date": jalali_date, "gregorian_date": gregorian_date,
                "description": "صدور اعتبار خرید باشگاه برای {}".format(str(customer_name or party.get("display_name") or "مشتری")),
                "source_module": "customer_club", "source_type": "credit_issuance",
                "source_id": source_entry_id, "source_document_no_snapshot": source_entry_id,
                "currency_code": currency, "idempotency_key": idempotency_key,
                "lines": [
                    {"account_id": "system-account-5310", "debit_minor": amount,
                     "description": "هزینه پاداش/اعتبار خرید باشگاه", "source_line_id": source_entry_id},
                    {"account_id": "system-account-2320", "credit_minor": amount,
                     "party_id": customer_id, "party_name_snapshot": str(customer_name or party.get("display_name") or "مشتری"),
                     "description": "اعتبار خرید باشگاه ایجادشده برای مشتری", "source_line_id": source_entry_id},
                ],
            }, actor_user_id)
        return {"journal_id": journal_id, "journal_no": journal_no, "already_applied": False}

    def reconcile_customer_club_credit_issuances(self, ledger_entries, actor_user_id):
        """Idempotently journal valid credit issuances, including pre-upgrade entries.

        A credit redemption that has a compensating benefit_reversal is intentionally
        not posted: its UI-side conversion failed and points were restored, so it must
        never reappear as an accounting liability on a later reconciliation pass.
        """
        entries = list(ledger_entries or ())
        compensated_source_ids = {
            str(entry.get("source_redemption_entry_id") or "").strip()
            for entry in entries
            if str(entry.get("entry_type") or "") == "benefit_reversal"
            and str(entry.get("redemption_type") or "") == "credit"
            and str(entry.get("source_redemption_entry_id") or "").strip()
        }
        count = 0
        for entry in entries:
            source_entry_id = str(entry.get("entry_id") or "").strip()
            if (str(entry.get("entry_type") or "") not in ("points_redemption", "reward_redemption")
                    or str(entry.get("redemption_type") or "") != "credit"
                    or source_entry_id in compensated_source_ids):
                continue
            self.issue_customer_club_credit(
                customer_id=entry.get("customer_id"), customer_name=entry.get("customer"),
                amount_minor=entry.get("benefit_amount_minor"),
                currency=entry.get("benefit_currency") or entry.get("currency"),
                source_entry_id=source_entry_id, actor_user_id=actor_user_id,
            )
            count += 1
        return count

    def get_customer_club_credit_application(self, invoice_id, active_only=True):
        clauses = ["a.invoice_id=?"]
        params = [str(invoice_id or "")]
        if active_only:
            clauses.extend(["j.status='posted'", "NOT EXISTS(SELECT 1 FROM accounting_journals r WHERE r.reversal_of_journal_id=j.id)"])
        row = self.database.connection.execute(
            "SELECT a.*,j.journal_no,j.status AS journal_status FROM customer_club_credit_applications a "
            "JOIN accounting_journals j ON j.id=a.journal_id WHERE " + " AND ".join(clauses) +
            " ORDER BY a.application_sequence DESC LIMIT 1", params,
        ).fetchone()
        return dict(row) if row else None

    def apply_customer_club_credit_to_invoice(self, invoice_id, amount_minor, actor_user_id,
                                              expected_customer_id="", expected_currency=""):
        """Apply the customer's club-credit liability to a confirmed sales receivable."""
        invoice_id = str(invoice_id or "").strip()
        actor_user_id = str(actor_user_id or "").strip()
        amount = self._minor(amount_minor)
        if not invoice_id or not actor_user_id or amount <= 0:
            raise AccountingValidationError("فاکتور، مبلغ اعتبار خرید و کاربر ثبت‌کننده باید مشخص باشند.")
        source = self.database.connection.execute(
            "SELECT * FROM accounting_source_documents WHERE document_type='sales_invoice' AND document_id=?",
            (invoice_id,),
        ).fetchone()
        if not source:
            raise AccountingValidationError("فاکتور هنوز در دفترکل ثبت نشده است؛ ابتدا همگام‌سازی اسناد فروش را اجرا کنید.")
        source = dict(source)
        customer_id = str(source.get("party_id") or "")
        currency = str(source.get("currency_code") or "").upper()
        if expected_customer_id and str(expected_customer_id) != customer_id:
            raise AccountingValidationError("مشتری اعتبار خرید با مشتری فاکتور یکسان نیست.")
        if expected_currency and str(expected_currency).upper() != currency:
            raise AccountingValidationError("واحد پول اعتبار خرید با واحد پول فاکتور یکسان نیست.")
        party = self.party_service.get_party(customer_id) if self.party_service else None
        if not party or "customer" not in party.get("roles", ()):
            raise AccountingValidationError("مشتری فاکتور برای تخصیص اعتبار خرید معتبر نیست.")
        if currency not in CURRENCIES:
            raise AccountingValidationError("واحد پول فاکتور برای تخصیص اعتبار خرید معتبر نیست.")

        current = self.get_customer_club_credit_application(invoice_id, active_only=True)
        if current:
            if (str(current.get("party_id") or "") == customer_id
                    and str(current.get("currency_code") or "") == currency
                    and int(current.get("amount_minor") or 0) == amount):
                return dict(current, already_applied=True)
            raise AccountingValidationError("برای این فاکتور قبلاً مبلغ دیگری از اعتبار خرید تخصیص داده شده است؛ اصلاح خودکار مجاز نیست.")
        available = self.get_party_control_balance("system-account-2320", customer_id, currency)
        if amount > available:
            raise AccountingValidationError("اعتبار خرید قابل استفاده کافی نیست؛ موجودی حسابداری {} است.".format(available))
        open_amount = self.get_open_document_balance("sales_invoice", invoice_id, currency)
        if amount > open_amount:
            raise AccountingValidationError("مبلغ اعتبار خرید از ماندهٔ قابل تسویهٔ فاکتور بیشتر است.")
        jalali_date, gregorian_date = self._customer_club_posting_date_pair()
        self._assert_period_open(gregorian_date)
        now = _now_text()
        application_id = _new_id()
        with self.database.transaction() as conn:
            existing = conn.execute(
                "SELECT a.*,j.journal_no,j.status AS journal_status FROM customer_club_credit_applications a "
                "JOIN accounting_journals j ON j.id=a.journal_id WHERE a.invoice_id=? AND j.status='posted' "
                "AND NOT EXISTS(SELECT 1 FROM accounting_journals r WHERE r.reversal_of_journal_id=j.id) "
                "ORDER BY a.application_sequence DESC LIMIT 1", (invoice_id,),
            ).fetchone()
            if existing:
                if (str(existing["party_id"]) == customer_id and str(existing["currency_code"]) == currency
                        and int(existing["amount_minor"]) == amount):
                    return dict(existing, already_applied=True)
                raise AccountingValidationError("اعتبار خرید این فاکتور هم‌زمان تغییر کرده است؛ دوباره بررسی کنید.")
            available = self.get_party_control_balance("system-account-2320", customer_id, currency)
            open_amount = self.get_open_document_balance("sales_invoice", invoice_id, currency)
            if amount > available or amount > open_amount:
                raise AccountingValidationError("ماندهٔ اعتبار خرید یا ماندهٔ فاکتور هم‌زمان تغییر کرده است؛ دوباره بررسی کنید.")
            sequence = int(conn.execute(
                "SELECT COALESCE(MAX(application_sequence),0)+1 FROM customer_club_credit_applications WHERE invoice_id=?",
                (invoice_id,),
            ).fetchone()[0] or 1)
            idempotency_key = "customer-club-credit-application:{}:{}".format(invoice_id, sequence)
            journal_id, journal_no = self._create_posted_journal_in_transaction(conn, {
                "jalali_date": jalali_date, "gregorian_date": gregorian_date,
                "description": "تخصیص اعتبار خرید باشگاه به فاکتور {}".format(source.get("document_no_snapshot") or invoice_id),
                "source_module": "customer_club", "source_type": "credit_application",
                "source_id": application_id, "source_document_no_snapshot": str(source.get("document_no_snapshot") or ""),
                "currency_code": currency, "idempotency_key": idempotency_key,
                "lines": [
                    {"account_id": "system-account-2320", "debit_minor": amount,
                     "party_id": customer_id, "party_name_snapshot": str(source.get("party_name_snapshot") or party.get("display_name") or "مشتری"),
                     "description": "مصرف اعتبار خرید باشگاه", "source_line_id": invoice_id},
                    {"account_id": "system-account-1130", "credit_minor": amount,
                     "party_id": customer_id, "party_name_snapshot": str(source.get("party_name_snapshot") or party.get("display_name") or "مشتری"),
                     "description": "تسویه بخشی از مطالبات فاکتور با اعتبار خرید باشگاه", "source_line_id": invoice_id},
                ],
            }, actor_user_id)
            conn.execute("""INSERT INTO customer_club_credit_applications(
                id,invoice_id,application_sequence,invoice_no_snapshot,party_id,party_name_snapshot,
                amount_minor,currency_code,journal_id,idempotency_key,created_at,created_by_user_id)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (application_id, invoice_id, sequence, str(source.get("document_no_snapshot") or ""), customer_id,
                 str(source.get("party_name_snapshot") or party.get("display_name") or "مشتری"), amount, currency,
                 journal_id, idempotency_key, now, actor_user_id))
            self._audit(conn, journal_id, "", actor_user_id, "customer_club.credit_applied",
                        {"invoice_id": invoice_id, "customer_id": customer_id, "amount_minor": amount,
                         "application_sequence": sequence})
        return {"id": application_id, "invoice_id": invoice_id, "amount_minor": amount,
                "currency_code": currency, "journal_id": journal_id, "journal_no": journal_no,
                "already_applied": False}

    def reverse_customer_club_credit_application(self, invoice_id, actor_user_id,
                                                 reason="برگشت تخصیص اعتبار خرید باشگاه"):
        """Reverse the active club-credit application without deleting the history."""
        invoice_id = str(invoice_id or "").strip()
        actor_user_id = str(actor_user_id or "").strip()
        reason = str(reason or "").strip() or "برگشت تخصیص اعتبار خرید باشگاه"
        if not invoice_id or not actor_user_id:
            raise AccountingValidationError("فاکتور و کاربر ثبت‌کننده برای برگشت اعتبار خرید مشخص نیست.")
        app = self.get_customer_club_credit_application(invoice_id, active_only=True)
        if not app:
            return {"reversed": False, "reason": "تخصیص فعال پیدا نشد."}
        original = self.get_journal(app["journal_id"])
        if not original or original.get("status") != "posted":
            raise AccountingValidationError("سند تخصیص اعتبار خرید فعال نیست؛ برگشت خودکار متوقف شد.")
        jalali_date, gregorian_date = self._customer_club_posting_date_pair()
        self._assert_period_open(gregorian_date)
        self._assert_period_open(original.get("gregorian_date"))
        with self.database.transaction() as conn:
            active = conn.execute(
                "SELECT 1 FROM customer_club_credit_applications a JOIN accounting_journals j ON j.id=a.journal_id "
                "WHERE a.id=? AND j.status='posted' AND NOT EXISTS(SELECT 1 FROM accounting_journals r WHERE r.reversal_of_journal_id=j.id)",
                (app["id"],),
            ).fetchone()
            if not active:
                return {"reversed": False, "reason": "تخصیص هم‌زمان برگشت خورده است."}
            reversal_id, reversal_no = self._create_reversal_journal_in_transaction(
                conn, original, jalali_date, gregorian_date, reason, actor_user_id,
            )
        return {"reversed": True, "reversal_journal_id": reversal_id,
                "reversal_journal_no": reversal_no, "application_id": app["id"]}

    def get_party_advance_balance(self, party_id, application_type, currency):
        """Return usable legacy plus all-person advance balance for one party."""
        if application_type == "customer_advance":
            account_ids = ("system-account-2300", "system-account-2310")
        elif application_type == "supplier_advance":
            account_ids = ("system-account-1170", "system-account-1190")
        else:
            raise AccountingValidationError("نوع مانده پیش‌دریافت یا پیش‌پرداخت معتبر نیست.")
        return sum(self.get_party_control_balance(account_id, party_id, currency)
                   for account_id in account_ids)

    def record_cash_transaction(self, payload, actor_user_id):
        """Post a real receipt/payment and all allocations atomically in the GL."""
        data = dict(payload or {})
        _validated_accounting_dates(data.get("jalali_date"), data.get("gregorian_date"))
        self._assert_period_open(data.get("gregorian_date"))
        idempotency_key = str(data.get("idempotency_key") or "").strip() or None
        if idempotency_key:
            existing = self.database.connection.execute(
                "SELECT * FROM cash_transactions WHERE idempotency_key=?", (idempotency_key,)).fetchone()
            if existing:
                existing_item = self.get_cash_transaction(existing["id"])
                requested_type = str(data.get("transaction_type") or "").strip()
                requested_target = str(data.get("payment_target") or "supplier").strip()
                requested_role = str(data.get("party_role") or "").strip()
                requested_owner_cost = dict(data.get("owner_cost_deduction") or {})
                if requested_type == "payment" and requested_target == "expense" and not requested_owner_cost:
                    requested_role = ""
                expected = (
                    requested_type,
                    str(data.get("party_id") or "").strip(),
                    requested_role,
                    str(data.get("financial_account_id") or "").strip(),
                    str(data.get("currency_code") or "").upper(),
                    self._minor(data.get("amount_minor")),
                    str(data.get("gregorian_date") or "").strip(),
                    str(data.get("jalali_date") or "").strip(),
                    str(data.get("method_code") or "cash"),
                    str(data.get("reference_no") or "").strip(),
                    str(data.get("description") or "").strip(),
                    str(data.get("expense_account_id") or "").strip(),
                )
                actual = (existing["transaction_type"], existing["party_id"],
                          existing["party_role"], existing["financial_account_id"], existing["currency_code"],
                          int(existing["amount_minor"]), existing["transaction_date"], existing["jalali_date"], existing["method_code"],
                          existing["reference_no"], existing["description"], str(existing["expense_account_id"] or ""))
                default_allocation_type = ("sales_invoice" if requested_type == "receipt" else
                                           "purchase_invoice" if requested_target == "supplier" else
                                           "cargo_owner_balance" if requested_target == "cargo_owner" else "")
                requested_allocations = sorted((
                    str(item.get("allocation_type") or default_allocation_type).strip(),
                    str(item.get("document_id") or "").strip(),
                    self._minor(item.get("amount_minor")),
                ) for item in (data.get("allocations") or ()))
                existing_allocations = sorted((
                    item["allocation_type"], item["document_id"], int(item["amount_minor"])
                ) for item in existing_item["allocations"])
                requested_components = sorted((
                    str(item.get("component_type") or ""),
                    self._minor(item.get("amount_minor")),
                    str(item.get("financial_account_id") or ""),
                    str(item.get("cheque_id") or ""),
                ) for item in (data.get("components") or ()))
                existing_components = sorted((
                    str(item.get("component_type") or ""), int(item.get("amount_minor") or 0),
                    str(item.get("financial_account_id") or ""), str(item.get("cheque_id") or ""),
                ) for item in existing_item.get("components", ()))
                requested_owner_allocations = sorted((
                    str(item.get("commission_entry_id") or ""), self._minor(item.get("amount_minor"))
                ) for item in (data.get("owner_allocations") or ()))
                existing_owner_allocations = sorted((
                    str(item.get("commission_entry_id") or ""), int(item.get("amount_minor") or 0)
                ) for item in existing_item.get("owner_allocations", ()))
                existing_owner_cost = existing_item.get("owner_cost_deduction") or {}
                requested_owner_cost_signature = (
                    str(requested_owner_cost.get("party_id") or ""),
                    str(requested_owner_cost.get("consignment_id") or ""),
                    self._minor(requested_owner_cost.get("amount_minor", 0)) if requested_owner_cost else 0,
                )
                existing_owner_cost_signature = (
                    str(existing_owner_cost.get("party_id") or ""),
                    str(existing_owner_cost.get("consignment_id") or ""),
                    int(existing_owner_cost.get("amount_minor") or 0),
                )
                if (expected != actual or requested_allocations != existing_allocations
                        or requested_components != existing_components
                        or requested_owner_allocations != existing_owner_allocations
                        or requested_owner_cost_signature != existing_owner_cost_signature):
                    raise AccountingValidationError("کلید جلوگیری از ثبت تکراری قبلاً برای عملیات مالی دیگری استفاده شده است.")
                return existing_item
        txn_type = str(data.get("transaction_type") or "").strip()
        if txn_type not in ("receipt", "payment"):
            raise AccountingValidationError("نوع عملیات باید دریافت یا پرداخت باشد.")
        currency = str(data.get("currency_code") or "").upper()
        if currency not in CURRENCIES:
            raise AccountingValidationError("واحد پول عملیات معتبر نیست.")
        amount = self._minor(data.get("amount_minor"))
        if amount <= 0:
            raise AccountingValidationError("مبلغ دریافت یا پرداخت باید بیشتر از صفر باشد.")
        jalali_date = str(data.get("jalali_date") or "").strip()
        gregorian_date = str(data.get("gregorian_date") or "").strip()
        description = str(data.get("description") or "").strip()
        if not jalali_date or not description:
            raise AccountingValidationError("تاریخ و شرح عملیات الزامی است.")
        try:
            datetime.strptime(gregorian_date, "%Y-%m-%d")
        except ValueError:
            raise AccountingValidationError("تاریخ میلادی عملیات معتبر نیست.")
        raw_components = list(data.get("components") or ())
        normalized_components = []
        account_links = {}
        if raw_components:
            component_total = 0
            active_accounts = {}
            if self.financial_setup_service is not None:
                active_accounts = {str(item.get("id")): item for item in
                                   self.financial_setup_service.get_accounts(active_only=True)}
                settings = self.financial_setup_service.get_settings() or {}
                base_currency = str(settings.get("base_currency") or "").upper()
                if base_currency and currency != base_currency:
                    raise AccountingValidationError("واحد پول عملیات باید با واحد پول پایه صندوق‌ها و بانک‌ها یکسان باشد.")
            for raw_component in raw_components:
                component = dict(raw_component or {})
                component_type = str(component.get("component_type") or "").strip()
                if component_type not in ("cash", "bank_transfer", "card_terminal", "cheque_received", "cheque_issued", "cheque_transfer"):
                    raise AccountingValidationError("نوع جزء دریافت یا پرداخت معتبر نیست.")
                part_amount = self._minor(component.get("amount_minor"))
                if part_amount <= 0:
                    raise AccountingValidationError("مبلغ هر جزء باید بیشتر از صفر باشد.")
                component_total += part_amount
                item = {"component_type": component_type, "amount_minor": part_amount,
                        "currency_code": currency, "financial_account_id": "",
                        "ledger_account_id": "", "account_title_snapshot": "",
                        "cheque_id": str(component.get("cheque_id") or ""),
                        "cheque_number_snapshot": str(component.get("cheque_number_snapshot") or ""),
                        "bank_name_snapshot": str(component.get("bank_name_snapshot") or ""),
                        "sayadi_id_snapshot": str(component.get("sayadi_id_snapshot") or "")}
                if component_type in ("cash", "bank_transfer", "card_terminal"):
                    account_id = str(component.get("financial_account_id") or "").strip()
                    expected_kind = "cashbox" if component_type == "cash" else "bank"
                    account_record = active_accounts.get(account_id) if active_accounts else None
                    if self.financial_setup_service is not None and not account_record:
                        raise AccountingValidationError("صندوق یا حساب بانکی یکی از اجزای عملیات فعال نیست.")
                    if account_record and str(account_record.get("account_kind")) != expected_kind:
                        raise AccountingValidationError("نوع حساب انتخاب‌شده با جزء نقدی یا واریز بانکی سازگار نیست.")
                    link_row = self.database.connection.execute(
                        "SELECT l.*,a.is_active,a.is_postable FROM financial_account_ledger_links l "
                        "JOIN chart_of_accounts a ON a.id=l.ledger_account_id WHERE l.financial_account_id=?",
                        (account_id,),
                    ).fetchone()
                    if not link_row or not link_row["is_active"] or not link_row["is_postable"]:
                        raise AccountingValidationError("حساب انتخاب‌شده در یکی از اجزای عملیات به دفترکل متصل نیست.")
                    item.update({"financial_account_id": account_id,
                                 "ledger_account_id": str(link_row["ledger_account_id"]),
                                 "account_title_snapshot": str(link_row["financial_account_title_snapshot"])})
                    account_links[account_id] = dict(link_row)
                elif component_type == "cheque_received":
                    if txn_type != "receipt" or not item["cheque_id"]:
                        raise AccountingValidationError("چک دریافتی فقط در سند دریافت و با شناسه چک معتبر قابل استفاده است.")
                    item["ledger_account_id"] = "system-account-1180"
                    item["account_title_snapshot"] = "چک دریافتنی"
                elif component_type == "cheque_issued":
                    if txn_type != "payment" or not item["cheque_id"]:
                        raise AccountingValidationError("چک صادرشده فقط در سند پرداخت قابل استفاده است.")
                    item["ledger_account_id"] = "system-account-2120"
                    item["account_title_snapshot"] = "چک پرداختنی"
                elif component_type == "cheque_transfer":
                    if txn_type != "payment" or not item["cheque_id"]:
                        raise AccountingValidationError("چک واگذارشده فقط در سند پرداخت قابل استفاده است.")
                    item["ledger_account_id"] = "system-account-1180"
                    item["account_title_snapshot"] = "واگذاری چک دریافتی"
                normalized_components.append(item)
            if component_total != amount:
                raise AccountingValidationError("جمع اجزای نقدی، بانکی و چک باید دقیقاً با مبلغ کل عملیات برابر باشد.")
            liquid_components = [c for c in normalized_components if c["financial_account_id"]]
            if liquid_components:
                primary = liquid_components[0]
                cash_account_id = primary["ledger_account_id"]
                financial_account_id = primary["financial_account_id"]
                financial_account_title_snapshot = primary["account_title_snapshot"]
            else:
                primary = normalized_components[0]
                financial_account_id = "__cheque_registry__"
                cash_account_id = primary["ledger_account_id"]
                financial_account_title_snapshot = "چک"
            if len(normalized_components) > 1:
                financial_account_id = "__multiple_components__"
                titles = []
                for component in normalized_components:
                    title = component["account_title_snapshot"] or component["component_type"]
                    if title not in titles:
                        titles.append(title)
                financial_account_title_snapshot = "ترکیبی: {}".format("، ".join(titles))
            if len(normalized_components) == 1:
                method = {"cash": "cash", "bank_transfer": "bank_transfer", "card_terminal": "card_terminal"}.get(normalized_components[0]["component_type"], "other")
            else:
                method = "other"
            link = {"ledger_account_id": cash_account_id,
                    "financial_account_title_snapshot": financial_account_title_snapshot,
                    "is_active": 1, "is_postable": 1}
        else:
            method = str(data.get("method_code") or "cash")
            if method not in ("cash", "bank_transfer", "card_terminal", "other"):
                raise AccountingValidationError("روش دریافت یا پرداخت معتبر نیست. چک تا زمان وصول واقعی وجه نقد محسوب نمی‌شود.")
            financial_account_id = str(data.get("financial_account_id") or "").strip()
            link = self.database.connection.execute(
                "SELECT l.*,a.is_active,a.is_postable FROM financial_account_ledger_links l "
                "JOIN chart_of_accounts a ON a.id=l.ledger_account_id WHERE l.financial_account_id=?",
                (financial_account_id,),
            ).fetchone()
            if not link or not link["is_active"] or not link["is_postable"]:
                raise AccountingValidationError("صندوق یا حساب بانکی انتخاب‌شده فعال و متصل به دفترکل نیست.")
            if self.financial_setup_service is not None:
                active_ids = {str(item.get("id")) for item in
                              self.financial_setup_service.get_accounts(active_only=True)}
                if financial_account_id not in active_ids:
                    raise AccountingValidationError("صندوق یا حساب بانکی غیرفعال شده و برای عملیات جدید قابل انتخاب نیست.")
                settings = self.financial_setup_service.get_settings() or {}
                base_currency = str(settings.get("base_currency") or "").upper()
                if base_currency and currency != base_currency:
                    raise AccountingValidationError("واحد پول عملیات باید با واحد پول پایه صندوق‌ها و بانک‌ها یکسان باشد.")
            cash_account_id = str(link["ledger_account_id"])
            financial_account_title_snapshot = str(link["financial_account_title_snapshot"])
        role = str(data.get("party_role") or "").strip()
        party_id = str(data.get("party_id") or "").strip()
        party = self.party_service.get_party(party_id) if self.party_service and party_id else None
        if txn_type == "receipt":
            if not party_id or not party or not party.get("is_active") or not party.get("roles"):
                raise AccountingValidationError("برای ثبت دریافت یا پیش‌دریافت، انتخاب شخص فعال با حداقل یک سمت الزامی است.")
            # Keep the selected role truthful when supplied; otherwise store a
            # stable role from the party registry without restricting receipt.
            if role not in party.get("roles", ()):
                role = "customer" if "customer" in party.get("roles", ()) else str(party["roles"][0])
            target_type = "sales_invoice"
        else:
            target_type = str(data.get("payment_target") or "supplier")
            if target_type == "supplier":
                role = "supplier"
                if not party or not party.get("is_active") or "supplier" not in party.get("roles", ()):
                    raise AccountingValidationError("برای پرداخت به تأمین‌کننده، انتخاب تأمین‌کننده فعال الزامی است.")
            elif target_type == "cargo_owner":
                role = "cargo_owner"
                if not party or not party.get("is_active") or "cargo_owner" not in party.get("roles", ()):
                    raise AccountingValidationError("برای پرداخت به صاحب بار، انتخاب صاحب بار فعال الزامی است.")
            elif target_type == "party_advance":
                if not party or not party.get("is_active") or not party.get("roles"):
                    raise AccountingValidationError("برای ثبت پیش‌پرداخت، انتخاب شخص فعال با هر سمتی الزامی است.")
                if role not in party.get("roles", ()):
                    role = "supplier" if "supplier" in party.get("roles", ()) else str(party["roles"][0])
            elif target_type == "broker_commission":
                if not party or not party.get("is_active") or "broker" not in party.get("roles", ()):
                    raise AccountingValidationError("برای پرداخت پورسانت، انتخاب واسطه‌گر فعال الزامی است.")
                # cash_transactions.party_role is a legacy enum limited to
                # customer/supplier/cargo_owner. Keep it empty for broker payments
                # rather than writing an unsupported value. The broker identity
                # remains on party_id/party_name_snapshot and on account 2210's
                # party subledger, while sales_broker_payments retains the exact
                # broker role and payment allocations.
                role = ""
            elif target_type == "expense":
                owner_cost_data = dict(data.get("owner_cost_deduction") or {})
                if owner_cost_data:
                    role = "cargo_owner"
                    if (not party or not party.get("is_active")
                            or "cargo_owner" not in party.get("roles", ())):
                        raise AccountingValidationError("برای کسر هزینه از طلب، انتخاب صاحب بار فعال الزامی است.")
                else:
                    role, party_id, party = "", "", None
            else:
                raise AccountingValidationError("نوع مقصد پرداخت معتبر نیست.")
        party_name = str((party or {}).get("display_name") or "")
        allocations = list(data.get("allocations") or ())
        total_allocated = 0
        normalized_allocations = []
        seen = set()
        for raw in allocations:
            item = dict(raw or {})
            allocation_type = str(item.get("allocation_type") or target_type)
            document_id = str(item.get("document_id") or "").strip()
            allocation_amount = self._minor(item.get("amount_minor"))
            if allocation_amount <= 0:
                raise AccountingValidationError("مبلغ تخصیص باید بیشتر از صفر باشد.")
            key = (allocation_type, document_id)
            if key in seen:
                raise AccountingValidationError("یک فاکتور را در یک عملیات بیش از یک بار انتخاب نکنید؛ مبلغ‌ها را در یک ردیف جمع کنید.")
            seen.add(key)
            if txn_type == "receipt":
                if "customer" not in party.get("roles", ()):
                    raise AccountingValidationError("این شخص نقش خریدار ندارد؛ مبلغ دریافتی به‌عنوان پیش‌دریافت از شخص ثبت می‌شود و به فاکتور فروش تخصیص نمی‌یابد.")
                expected_type = "sales_invoice"
            elif target_type == "supplier":
                expected_type = "purchase_invoice"
            elif target_type == "cargo_owner":
                expected_type = "cargo_owner_balance"
            elif target_type == "broker_commission":
                raise AccountingValidationError("تخصیص پرداخت واسطه از دفتر پورسانت انجام می‌شود، نه از تخصیص فاکتورهای عادی.")
            else:
                raise AccountingValidationError("هزینه یا پیش‌پرداخت به شخص نباید به فاکتور تخصیص داده شود.")
            if allocation_type != expected_type:
                raise AccountingValidationError("نوع فاکتور با نوع عملیات دریافت یا پرداخت سازگار نیست.")
            if allocation_type in ("sales_invoice", "purchase_invoice"):
                if not document_id:
                    raise AccountingValidationError("فاکتور برای تخصیص وجه مشخص نشده است.")
                source_document = self.database.connection.execute(
                    "SELECT * FROM accounting_source_documents WHERE document_type=? AND document_id=?",
                    (allocation_type, document_id),
                ).fetchone()
                if not source_document:
                    raise AccountingValidationError("فاکتور انتخاب‌شده هنوز در دفتر مالی ثبت نشده است.")
                if str(source_document["party_id"]) != party_id:
                    raise AccountingValidationError("فاکتور انتخاب‌شده متعلق به طرف حساب جاری نیست.")
                if str(source_document["currency_code"]) != currency:
                    raise AccountingValidationError("واحد پول فاکتور با عملیات دریافت یا پرداخت یکسان نیست.")
                open_amount = self.get_open_document_balance(allocation_type, document_id, currency)
                if open_amount <= 0 or allocation_amount > open_amount:
                    raise AccountingValidationError("مبلغ تخصیص از مانده باز فاکتور بیشتر است یا سند حسابداری آن هنوز ثبت نشده است.")
                doc_no = str(source_document["document_no_snapshot"] or "")
                normalized_allocations.append({
                    "allocation_type": allocation_type, "document_id": document_id,
                    "document_no_snapshot": doc_no, "party_id": party_id,
                    "party_name_snapshot": party_name, "amount_minor": allocation_amount,
                })
            else:
                open_amount = self.get_party_control_balance(
                    "system-account-2200", party_id, currency, end_date=gregorian_date)
                if allocation_amount > open_amount:
                    raise AccountingValidationError("مبلغ پرداخت از طلب قطعی و ثبت‌شده صاحب بار بیشتر است.")
                normalized_allocations.append({
                    "allocation_type": allocation_type, "document_id": "",
                    "document_no_snapshot": "مانده طلب صاحب بار", "party_id": party_id,
                    "party_name_snapshot": party_name, "amount_minor": allocation_amount,
                })
            total_allocated += allocation_amount
        owner_source_allocations = []
        raw_owner_allocations = list(data.get("owner_allocations") or ())
        if raw_owner_allocations:
            if txn_type != "payment" or target_type != "cargo_owner" or not party_id:
                raise AccountingValidationError("ریزتخصیص سهم صاحب بار فقط برای پرداخت به صاحب بار مجاز است.")
            seen_owner_sources = set()
            owner_source_total = 0
            for raw_owner in raw_owner_allocations:
                item = dict(raw_owner or {})
                entry_id = str(item.get("commission_entry_id") or "").strip()
                invoice_id = str(item.get("invoice_id") or "").strip()
                amount_part = self._minor(item.get("amount_minor"))
                cap = self._minor(item.get("source_payable_cap_minor"))
                if not entry_id or not invoice_id or amount_part <= 0 or cap <= 0:
                    raise AccountingValidationError("مشخصات سهم فاکتور صاحب بار برای تخصیص کامل نیست.")
                if entry_id in seen_owner_sources:
                    raise AccountingValidationError("سهم یک ردیف فاکتور را در یک عملیات بیش از یک بار وارد نکنید.")
                seen_owner_sources.add(entry_id)
                already_row = self.database.connection.execute(
                    """SELECT COALESCE(SUM(a.amount_minor),0) AS amount_minor
                       FROM cash_transaction_owner_allocations a
                       JOIN cash_transactions t ON t.id=a.transaction_id
                       WHERE a.commission_entry_id=? AND a.party_id=? AND a.currency_code=?
                         AND t.status='posted' AND t.transaction_date<=?""",
                    (entry_id, party_id, currency, gregorian_date),
                ).fetchone()
                already = int(already_row["amount_minor"] or 0)
                if amount_part > max(0, cap - already):
                    raise AccountingValidationError("مبلغ پرداخت از ماندهٔ تخصیص‌نیافتهٔ سهم همین فاکتور/بارنامه بیشتر است.")
                owner_source_total += amount_part
                owner_source_allocations.append({
                    "commission_entry_id": entry_id, "invoice_id": invoice_id,
                    "consignment_id": str(item.get("consignment_id") or ""),
                    "invoice_no_snapshot": str(item.get("invoice_no_snapshot") or ""),
                    "source_document_no_snapshot": str(item.get("source_document_no_snapshot") or ""),
                    "source_payable_cap_minor": cap, "amount_minor": amount_part,
                    "party_id": party_id, "party_name_snapshot": party_name,
                })
            if owner_source_total != total_allocated:
                raise AccountingValidationError("جمع ریزتخصیص سهم فاکتورها باید دقیقاً با جمع تخصیص طلب صاحب بار برابر باشد.")
        if total_allocated > amount:
            raise AccountingValidationError("جمع تخصیص‌ها از مبلغ دریافت یا پرداخت بیشتر است.")
        expense_account_id = str(data.get("expense_account_id") or "").strip()
        owner_cost_deduction = None
        unallocated = amount - total_allocated
        allow_unallocated_advance = bool(data.get("allow_unallocated_advance"))
        # Any amount that is not attached to an invoice/owner payable is an
        # advance, not an implicit side effect of choosing a party. Require the
        # caller to record the user's explicit choice. Selecting the dedicated
        # "party advance" target is itself an explicit choice; expenses are a
        # separate operation and are not advances.
        explicit_advance_target = txn_type == "payment" and target_type == "party_advance"
        broker_commission_payment = txn_type == "payment" and target_type == "broker_commission"
        expense_operation = txn_type == "payment" and target_type == "expense"
        if unallocated > 0 and not (allow_unallocated_advance or explicit_advance_target or broker_commission_payment or expense_operation):
            raise AccountingValidationError(
                "بخشی از مبلغ به فاکتور یا طلب مشخصی تخصیص نیافته است؛ "
                "برای ثبت آن به‌عنوان پیش‌دریافت / پیش‌پرداخت، گزینهٔ ثبت بدون تخصیص را فعال کنید."
            )
        if broker_commission_payment and normalized_allocations:
            raise AccountingValidationError("پرداخت پورسانت واسطه از دفتر اختصاصی واسطه تخصیص داده می‌شود.")
        if txn_type == "payment" and target_type == "expense":
            expense = self.get_account(expense_account_id)
            if not expense or not expense["is_active"] or not expense["is_postable"] or expense["account_type"] != "expense":
                raise AccountingValidationError("برای پرداخت هزینه، انتخاب حساب هزینه فعال الزامی است.")
            if allocations:
                raise AccountingValidationError("پرداخت هزینه نباید تخصیص فاکتوری داشته باشد.")
            raw_owner_cost = dict(data.get("owner_cost_deduction") or {})
            if raw_owner_cost:
                deduction_party_id = str(raw_owner_cost.get("party_id") or party_id).strip()
                consignment_id = str(raw_owner_cost.get("consignment_id") or "").strip()
                consignment_no = str(raw_owner_cost.get("consignment_no_snapshot") or "").strip()
                title = str(raw_owner_cost.get("title_snapshot") or description).strip()
                deduction_amount = self._minor(raw_owner_cost.get("amount_minor", amount))
                if not party or deduction_party_id != party_id or "cargo_owner" not in party.get("roles", ()):
                    raise AccountingValidationError("شخص انتخاب‌شده برای کسر هزینه باید همان صاحب بار فعال باشد.")
                if not consignment_id or not consignment_no or not title:
                    raise AccountingValidationError("برای کسر هزینه، انتخاب بارنامه و ثبت شرح هزینه الزامی است.")
                if deduction_amount <= 0 or deduction_amount > amount:
                    raise AccountingValidationError("مبلغ کسر از صاحب بار باید بیشتر از صفر و حداکثر برابر مبلغ همین هزینه باشد.")
                owner_cost_deduction = {
                    "party_id": party_id, "party_name_snapshot": party_name,
                    "consignment_id": consignment_id,
                    "consignment_no_snapshot": consignment_no,
                    "title_snapshot": title, "amount_minor": deduction_amount,
                }
        elif txn_type == "payment" and target_type == "cargo_owner":
            if not normalized_allocations and not allow_unallocated_advance:
                raise AccountingValidationError(
                    "برای پرداخت به صاحب بار، ردیف طلب را انتخاب کنید یا گزینهٔ ثبت پیش‌پرداخت بدون تخصیص را فعال کنید."
                )
        elif txn_type == "payment" and target_type == "party_advance":
            if normalized_allocations:
                raise AccountingValidationError("پیش‌پرداخت به شخص باید بدون تخصیص فاکتوری ثبت شود.")

        txn_id = _new_id()
        now = _now_text()
        with self.database.transaction() as conn:
            # Re-check open balances after BEGIN IMMEDIATE. Two users may have
            # loaded the same invoice at once; only the first may consume its
            # remaining amount.
            for item in normalized_allocations:
                if item["allocation_type"] in ("sales_invoice", "purchase_invoice"):
                    source_document = conn.execute(
                        "SELECT party_id,currency_code FROM accounting_source_documents WHERE document_type=? AND document_id=?",
                        (item["allocation_type"], item["document_id"]),
                    ).fetchone()
                    if (not source_document or str(source_document["party_id"]) != party_id
                            or str(source_document["currency_code"]) != currency):
                        raise AccountingValidationError("مالکیت یا واحد پول فاکتور پیش از ثبت عملیات تغییر کرده است؛ دوباره انتخاب کنید.")
                    current_open = self.get_open_document_balance(
                        item["allocation_type"], item["document_id"], currency)
                    if int(item["amount_minor"]) > current_open:
                        raise AccountingValidationError("مانده فاکتور هم‌زمان تغییر کرده است؛ فهرست را تازه‌سازی و دوباره تخصیص دهید.")
                elif item["allocation_type"] == "cargo_owner_balance":
                    current_open = self.get_party_control_balance(
                        "system-account-2200", party_id, currency, end_date=gregorian_date)
                    if int(item["amount_minor"]) > current_open:
                        raise AccountingValidationError("مانده طلب صاحب بار هم‌زمان تغییر کرده است؛ فهرست را تازه‌سازی کنید.")
            for owner_item in owner_source_allocations:
                already_row = conn.execute(
                    """SELECT COALESCE(SUM(a.amount_minor),0) AS amount_minor
                       FROM cash_transaction_owner_allocations a
                       JOIN cash_transactions t ON t.id=a.transaction_id
                       WHERE a.commission_entry_id=? AND a.party_id=? AND a.currency_code=?
                         AND t.status='posted' AND t.transaction_date<=?""",
                    (owner_item["commission_entry_id"], party_id, currency, gregorian_date),
                ).fetchone()
                already = int(already_row["amount_minor"] or 0)
                if int(owner_item["amount_minor"]) > max(0, int(owner_item["source_payable_cap_minor"]) - already):
                    raise AccountingValidationError("مانده سهم این فاکتور/بارنامه هم‌زمان تغییر کرده است؛ فهرست را تازه‌سازی کنید.")
            if owner_source_allocations:
                dated_owner_balance = self.get_party_control_balance(
                    "system-account-2200", party_id, currency, end_date=gregorian_date)
                if sum(int(item["amount_minor"]) for item in owner_source_allocations) > dated_owner_balance:
                    raise AccountingValidationError("مجموع پرداخت از طلب قطعی صاحب بار تا تاریخ عملیات بیشتر است.")
            # Some specialized bank operations (for example recorded card-to-card
            # transfers) explicitly require sufficient funds. Check those source
            # accounts under the same ledger write lock, not only in the UI.
            protected_bank_ids = {str(value).strip() for value in
                                  (data.get("nonnegative_bank_account_ids") or ()) if str(value).strip()}
            if txn_type == "payment" and protected_bank_ids:
                component_totals = {}
                for component in normalized_components:
                    account_id = str(component.get("financial_account_id") or "")
                    if account_id in protected_bank_ids:
                        component_totals[account_id] = component_totals.get(account_id, 0) + int(component["amount_minor"])
                if set(component_totals) != protected_bank_ids:
                    raise AccountingValidationError("حساب بانکی محافظت‌شده در اجزای پرداخت انتخاب نشده است.")
                for account_id, outgoing_amount in component_totals.items():
                    account_link = conn.execute(
                        "SELECT l.ledger_account_id,l.financial_account_kind,a.normal_side "
                        "FROM financial_account_ledger_links l JOIN chart_of_accounts a "
                        "ON a.id=l.ledger_account_id WHERE l.financial_account_id=?",
                        (account_id,),
                    ).fetchone()
                    if not account_link or account_link["financial_account_kind"] != "bank" or account_link["normal_side"] != "debit":
                        raise AccountingValidationError("حساب بانکی انتقال معتبر یا متصل به دفترکل نیست.")
                    available = self.get_account_balance(account_link["ledger_account_id"], currency)["normal_balance_minor"]
                    if int(available) < outgoing_amount:
                        raise AccountingValidationError("موجودی حساب بانکی برای این انتقال کافی نیست؛ ابتدا موجودی همین حساب را تأمین کنید.")
            # Every cashbox payment must be funded, not only specialized bank
            # transfers. Validate each source account under the same BEGIN IMMEDIATE
            # journal transaction so concurrent payments cannot overdraw it.
            if txn_type == "payment":
                cash_outgoing = {}
                if normalized_components:
                    for component in normalized_components:
                        if component.get("component_type") == "cash":
                            account_id = str(component.get("financial_account_id") or "")
                            cash_outgoing[account_id] = cash_outgoing.get(account_id, 0) + int(component["amount_minor"])
                else:
                    # sqlite3.Row deliberately has no .get(); the normal
                    # single-account path may return a Row while the split-
                    # component path supplies a dict. Read both safely.
                    link_kind = ""
                    if link:
                        try:
                            link_kind = str(link["financial_account_kind"] or "")
                        except (KeyError, IndexError, TypeError):
                            link_kind = str(link.get("financial_account_kind") or "") if isinstance(link, dict) else ""
                    if link_kind == "cashbox":
                        cash_outgoing[str(financial_account_id)] = int(amount)
                for cash_financial_id, outgoing_amount in cash_outgoing.items():
                    cash_link = conn.execute(
                        "SELECT l.ledger_account_id,l.financial_account_kind,a.normal_side "
                        "FROM financial_account_ledger_links l JOIN chart_of_accounts a "
                        "ON a.id=l.ledger_account_id WHERE l.financial_account_id=?",
                        (cash_financial_id,),
                    ).fetchone()
                    if (not cash_link or cash_link["financial_account_kind"] != "cashbox"
                            or cash_link["normal_side"] != "debit"):
                        raise AccountingValidationError("صندوق انتخاب‌شده به‌درستی به دفترکل متصل نیست.")
                    available = int(self.get_account_balance(cash_link["ledger_account_id"], currency)["normal_balance_minor"])
                    if outgoing_amount > available:
                        raise AccountingValidationError("موجودی صندوق برای این پرداخت کافی نیست؛ پرداخت بدون ثبت سند لغو شد.")
            seq_key = "cash_receipt" if txn_type == "receipt" else "cash_payment"
            seq = int(conn.execute("SELECT next_number FROM accounting_sequences WHERE sequence_key=?", (seq_key,)).fetchone()[0])
            conn.execute("UPDATE accounting_sequences SET next_number=? WHERE sequence_key=?", (seq + 1, seq_key))
            transaction_no = ("REC-{:08d}" if txn_type == "receipt" else "PAY-{:08d}").format(seq)
            cash_account_id = str(link["ledger_account_id"])
            lines = []
            if normalized_components:
                for component in normalized_components:
                    component_account = component["ledger_account_id"]
                    component_description = component["account_title_snapshot"]
                    if txn_type == "receipt":
                        component_line = {
                            "account_id": component_account,
                            "debit_minor": component["amount_minor"],
                            "description": ("دریافت از {} از طریق {}".format(party_name, component_description)
                                            if party_name else "دریافت از طریق {}".format(component_description)),
                        }
                    else:
                        component_line = {
                            "account_id": component_account,
                            "credit_minor": component["amount_minor"],
                            "description": ("پرداخت به {} از طریق {}".format(party_name, component_description)
                                            if party_name else "پرداخت از طریق {}".format(component_description)),
                        }
                    # Bank/cash account statements should identify the counterparty
                    # where the source transaction has a registered person. Store
                    # the party metadata on the asset-side line too, without
                    # changing any debit/credit amounts or their allocation logic.
                    if party_id and party_name:
                        # The bank/cash control account is not a party subledger
                        # account, so retain a descriptive snapshot only (without
                        # assigning a party_id that this GL account disallows).
                        component_line["party_name_snapshot"] = party_name
                    lines.append(component_line)
                if txn_type == "receipt":
                    for item in normalized_allocations:
                        lines.append({"account_id": "system-account-1130", "credit_minor": item["amount_minor"],
                                      "party_id": party_id, "description": "تخصیص دریافت به فاکتور {}".format(item["document_no_snapshot"]),
                                      "source_line_id": item["document_id"]})
                    if unallocated:
                        advance_account_id = ("system-account-2300" if "customer" in party.get("roles", ())
                                              else "system-account-2310")
                        lines.append({"account_id": advance_account_id, "credit_minor": unallocated,
                                      "party_id": party_id, "description": "پیش‌دریافت تخصیص‌نیافته از شخص"})
                elif target_type == "supplier":
                    for item in normalized_allocations:
                        lines.append({"account_id": "system-account-2100", "debit_minor": item["amount_minor"],
                                      "party_id": party_id, "description": "پرداخت بدهی فاکتور خرید {}".format(item["document_no_snapshot"]),
                                      "source_line_id": item["document_id"]})
                    if unallocated:
                        lines.append({"account_id": "system-account-1170", "debit_minor": unallocated,
                                      "party_id": party_id, "description": "پیش‌پرداخت تخصیص‌نیافته تأمین‌کننده"})
                elif target_type == "party_advance":
                    lines.append({"account_id": "system-account-1190", "debit_minor": amount,
                                  "party_id": party_id, "description": "پیش‌پرداخت به شخص"})
                elif target_type == "cargo_owner":
                    for item in normalized_allocations:
                        lines.append({"account_id": "system-account-2200", "debit_minor": item["amount_minor"],
                                      "party_id": party_id, "description": "پرداخت به صاحب بار از محل طلب قطعی"})
                    if unallocated:
                        lines.append({"account_id": "system-account-1190", "debit_minor": unallocated,
                                      "party_id": party_id,
                                      "description": "مانده پرداخت بیش از طلب فعلی؛ پیش‌پرداخت به صاحب بار"})
                elif target_type == "broker_commission":
                    lines.append({"account_id": "system-account-2210", "debit_minor": amount,
                                  "party_id": party_id, "party_name_snapshot": party_name,
                                  "description": "تسویه پورسانت واسطه‌گر {}".format(party_name)})
                else:
                    lines.append({"account_id": expense_account_id, "debit_minor": amount, "description": description})
                    if owner_cost_deduction:
                        lines.extend([
                            {"account_id": "system-account-2200", "debit_minor": owner_cost_deduction["amount_minor"],
                             "party_id": party_id, "party_name_snapshot": party_name,
                             "consignment_id": owner_cost_deduction["consignment_id"],
                             "source_line_id": owner_cost_deduction["consignment_id"],
                             "description": "کسر {} از طلب صاحب بار بابت بارنامه {}".format(
                                 owner_cost_deduction["title_snapshot"], owner_cost_deduction["consignment_no_snapshot"])},
                            {"account_id": expense_account_id, "credit_minor": owner_cost_deduction["amount_minor"],
                             "description": "ثبت سهم هزینه بر عهده صاحب بار"},
                        ])
            elif txn_type == "receipt":
                lines.append({"account_id": cash_account_id, "debit_minor": amount,
                              "description": "دریافت وجه در صندوق/بانک {}".format(link["financial_account_title_snapshot"])})
                for item in normalized_allocations:
                    lines.append({"account_id": "system-account-1130", "credit_minor": item["amount_minor"],
                                  "party_id": party_id, "description": "تخصیص دریافت به فاکتور {}".format(item["document_no_snapshot"]),
                                  "source_line_id": item["document_id"]})
                if unallocated:
                    advance_account_id = ("system-account-2300" if "customer" in party.get("roles", ())
                                          else "system-account-2310")
                    lines.append({"account_id": advance_account_id, "credit_minor": unallocated,
                                  "party_id": party_id, "description": "پیش‌دریافت تخصیص‌نیافته از شخص"})
            elif target_type == "supplier":
                for item in normalized_allocations:
                    lines.append({"account_id": "system-account-2100", "debit_minor": item["amount_minor"],
                                  "party_id": party_id, "description": "پرداخت بدهی فاکتور خرید {}".format(item["document_no_snapshot"]),
                                  "source_line_id": item["document_id"]})
                if unallocated:
                    lines.append({"account_id": "system-account-1170", "debit_minor": unallocated,
                                  "party_id": party_id, "description": "پیش‌پرداخت تخصیص‌نیافته تأمین‌کننده"})
                lines.append({"account_id": cash_account_id, "credit_minor": amount,
                              "description": "پرداخت به تأمین‌کننده از {}".format(link["financial_account_title_snapshot"])})
            elif target_type == "cargo_owner":
                for item in normalized_allocations:
                    lines.append({"account_id": "system-account-2200", "debit_minor": item["amount_minor"],
                                  "party_id": party_id, "description": "پرداخت به صاحب بار از محل طلب قطعی"})
                # A cheque/payment component may legitimately exceed the currently
                # payable waybill allocation. Keep the excess as an advance to the
                # same party instead of rejecting an otherwise valid payment or
                # creating an unbalanced journal. The payable portion remains
                # capped by the owner's posted balance and source-level allocations.
                if unallocated:
                    lines.append({"account_id": "system-account-1190", "debit_minor": unallocated,
                                  "party_id": party_id,
                                  "description": "مانده پرداخت بیش از طلب فعلی؛ پیش‌پرداخت به صاحب بار"})
                if not normalized_components:
                    lines.append({"account_id": cash_account_id, "credit_minor": amount,
                                  "description": "پرداخت به صاحب بار از {}".format(link["financial_account_title_snapshot"])})
            elif target_type == "broker_commission":
                lines = [
                    {"account_id": "system-account-2210", "debit_minor": amount,
                     "party_id": party_id, "party_name_snapshot": party_name,
                     "description": "تسویه پورسانت واسطه‌گر {}".format(party_name)},
                    {"account_id": cash_account_id, "credit_minor": amount,
                     "description": "پرداخت پورسانت واسطه از {}".format(link["financial_account_title_snapshot"])},
                ]
            elif target_type == "party_advance":
                lines = [
                    {"account_id": "system-account-1190", "debit_minor": amount,
                     "party_id": party_id, "description": "پیش‌پرداخت به شخص"},
                    {"account_id": cash_account_id, "credit_minor": amount,
                     "description": "پرداخت پیش‌پرداخت به شخص از {}".format(link["financial_account_title_snapshot"])},
                ]
            else:
                lines = [
                    {"account_id": expense_account_id, "debit_minor": amount, "description": description},
                    {"account_id": cash_account_id, "credit_minor": amount,
                     "description": "پرداخت هزینه از {}".format(link["financial_account_title_snapshot"])},
                ]
                if owner_cost_deduction:
                    lines.extend([
                        {"account_id": "system-account-2200", "debit_minor": owner_cost_deduction["amount_minor"],
                         "party_id": party_id, "party_name_snapshot": party_name,
                         "consignment_id": owner_cost_deduction["consignment_id"],
                         "source_line_id": owner_cost_deduction["consignment_id"],
                         "description": "کسر {} از طلب صاحب بار بابت بارنامه {}".format(
                             owner_cost_deduction["title_snapshot"], owner_cost_deduction["consignment_no_snapshot"])},
                        {"account_id": expense_account_id, "credit_minor": owner_cost_deduction["amount_minor"],
                         "description": "ثبت سهم هزینه بر عهده صاحب بار"},
                    ])
            journal_payload = {
                "jalali_date": jalali_date, "gregorian_date": gregorian_date,
                "description": "{} {}".format("دریافت" if txn_type == "receipt" else "پرداخت", transaction_no),
                "source_module": "cashbank", "source_type": "cash_receipt" if txn_type == "receipt" else "cash_payment",
                "source_id": txn_id, "source_document_no_snapshot": transaction_no,
                "currency_code": currency, "idempotency_key": "cash-transaction:{}".format(txn_id),
                "lines": lines,
            }
            journal_id, _journal_no = self._create_posted_journal_in_transaction(conn, journal_payload, actor_user_id)
            conn.execute("""INSERT INTO cash_transactions(
                id,transaction_no,transaction_type,transaction_date,jalali_date,party_id,party_role,
                party_name_snapshot,financial_account_id,ledger_account_id,financial_account_title_snapshot,
                amount_minor,currency_code,method_code,reference_no,description,expense_account_id,
                journal_id,status,reversal_journal_id,idempotency_key,created_at,created_by_user_id)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?, 'posted',NULL,?,?,?)""",
                (txn_id, transaction_no, txn_type, gregorian_date, jalali_date, party_id, role,
                 party_name, financial_account_id, cash_account_id, financial_account_title_snapshot,
                 amount, currency, method, str(data.get("reference_no") or "").strip(), description,
                 (expense_account_id or None), journal_id, idempotency_key, now, str(actor_user_id)))
            if owner_cost_deduction:
                conn.execute("""INSERT INTO accounting_owner_cost_deductions(
                    id,source_type,source_id,revision_no,party_id,party_name_snapshot,
                    consignment_id,consignment_no_snapshot,title_snapshot,amount_minor,
                    currency_code,document_date,jalali_date,journal_id,transaction_id,
                    created_at,created_by_user_id)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (_new_id(), "cash_expense", txn_id, 1, party_id, party_name,
                     owner_cost_deduction["consignment_id"], owner_cost_deduction["consignment_no_snapshot"],
                     owner_cost_deduction["title_snapshot"], owner_cost_deduction["amount_minor"],
                     currency, gregorian_date, jalali_date, journal_id, txn_id, now, str(actor_user_id)))
            for component in normalized_components:
                conn.execute("""INSERT INTO cash_transaction_components(
                    id,transaction_id,component_type,amount_minor,currency_code,financial_account_id,
                    ledger_account_id,account_title_snapshot,cheque_id,cheque_number_snapshot,
                    bank_name_snapshot,sayadi_id_snapshot,created_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
                    _new_id(), txn_id, component["component_type"], component["amount_minor"], currency,
                    component["financial_account_id"], component["ledger_account_id"],
                    component["account_title_snapshot"], component["cheque_id"],
                    component["cheque_number_snapshot"], component["bank_name_snapshot"],
                    component["sayadi_id_snapshot"], now,
                ))
            for item in normalized_allocations:
                conn.execute("""INSERT INTO cash_transaction_allocations(
                    id,transaction_id,allocation_type,document_id,document_no_snapshot,party_id,
                    party_name_snapshot,amount_minor,currency_code,created_at)
                    VALUES(?,?,?,?,?,?,?,?,?,?)""",
                    (_new_id(), txn_id, item["allocation_type"], item["document_id"],
                     item["document_no_snapshot"], item["party_id"], item["party_name_snapshot"],
                     item["amount_minor"], currency, now))
            for item in owner_source_allocations:
                conn.execute("""INSERT INTO cash_transaction_owner_allocations(
                    id,transaction_id,commission_entry_id,invoice_id,consignment_id,
                    invoice_no_snapshot,source_document_no_snapshot,source_payable_cap_minor,
                    amount_minor,party_id,party_name_snapshot,currency_code,transaction_date,
                    created_at,created_by_user_id)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (_new_id(), txn_id, item["commission_entry_id"], item["invoice_id"],
                     item["consignment_id"], item["invoice_no_snapshot"],
                     item["source_document_no_snapshot"], item["source_payable_cap_minor"],
                     item["amount_minor"], item["party_id"], item["party_name_snapshot"],
                     currency, gregorian_date, now, str(actor_user_id)))
            self._audit(conn, journal_id, cash_account_id, actor_user_id, "cash_transaction.posted",
                         {"transaction_id": txn_id, "transaction_no": transaction_no,
                          "transaction_type": txn_type, "amount_minor": amount,
                          "allocated_minor": total_allocated, "unallocated_minor": unallocated})
        return self.get_cash_transaction(txn_id)

    def get_cash_transaction(self, transaction_id):
        row = self.database.connection.execute(
            "SELECT * FROM cash_transactions WHERE id=?", (str(transaction_id),)).fetchone()
        if not row:
            return None
        result = dict(row)
        result["expense_account_title_snapshot"] = ""
        expense_account_id = str(result.get("expense_account_id") or "").strip()
        if expense_account_id:
            expense_row = self.database.connection.execute(
                "SELECT account_name FROM chart_of_accounts WHERE id=?", (expense_account_id,)
            ).fetchone()
            if expense_row:
                result["expense_account_title_snapshot"] = str(expense_row["account_name"] or "")
        result["allocations"] = [dict(item) for item in self.database.connection.execute(
            "SELECT * FROM cash_transaction_allocations WHERE transaction_id=? ORDER BY created_at,id",
            (str(transaction_id),)).fetchall()]
        result["owner_allocations"] = [dict(item) for item in self.database.connection.execute(
            "SELECT * FROM cash_transaction_owner_allocations WHERE transaction_id=? ORDER BY created_at,id",
            (str(transaction_id),)).fetchall()] if self.database.connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='cash_transaction_owner_allocations'").fetchone() else []
        result["components"] = [dict(item) for item in self.database.connection.execute(
            "SELECT * FROM cash_transaction_components WHERE transaction_id=? ORDER BY created_at,id",
            (str(transaction_id),)).fetchall()] if self.database.connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='cash_transaction_components'").fetchone() else []
        owner_cost_rows = self.database.connection.execute(
            "SELECT * FROM accounting_owner_cost_deductions WHERE source_type='cash_expense' AND source_id=? ORDER BY revision_no",
            (str(transaction_id),)).fetchall() if self.database.connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='accounting_owner_cost_deductions'").fetchone() else []
        owner_cost_total = sum(int(item["amount_minor"] or 0) for item in owner_cost_rows)
        result["owner_cost_deduction"] = dict(owner_cost_rows[0]) if owner_cost_rows else {}
        result["owner_cost_deduction"]["amount_minor"] = owner_cost_total if owner_cost_rows else 0
        result["owner_cost_deduction"]["history"] = [dict(item) for item in owner_cost_rows]
        result["journal"] = self.get_journal(result["journal_id"])
        result["lifecycle_events"] = self.get_cash_transaction_lifecycle_history(str(transaction_id))
        transaction_key = str(transaction_id)
        sourced_events = [event for event in result["lifecycle_events"]
                          if str(event.get("transaction_id") or "") == transaction_key]
        replacement_events = [event for event in result["lifecycle_events"]
                              if str(event.get("replacement_transaction_id") or "") == transaction_key]
        if sourced_events:
            lifecycle_event = sourced_events[-1]
            result["lifecycle_event_type"] = lifecycle_event.get("event_type") or ""
            result["lifecycle_source_transaction_id"] = transaction_key
            result["lifecycle_replacement_transaction_id"] = lifecycle_event.get("replacement_transaction_id") or ""
        elif replacement_events:
            lifecycle_event = replacement_events[-1]
            result["lifecycle_event_type"] = lifecycle_event.get("event_type") or ""
            result["lifecycle_source_transaction_id"] = lifecycle_event.get("transaction_id") or ""
            result["lifecycle_replacement_transaction_id"] = transaction_key
        elif result["lifecycle_events"]:
            lifecycle_event = result["lifecycle_events"][-1]
            result["lifecycle_event_type"] = lifecycle_event.get("event_type") or ""
            result["lifecycle_source_transaction_id"] = lifecycle_event.get("transaction_id") or ""
            result["lifecycle_replacement_transaction_id"] = lifecycle_event.get("replacement_transaction_id") or ""
        else:
            result["lifecycle_event_type"] = ""
            result["lifecycle_source_transaction_id"] = ""
            result["lifecycle_replacement_transaction_id"] = ""
        return result

    def list_cash_transactions(self, transaction_type=None, party_id="", start_date=None, end_date=None,
                               limit=500, expense_only=False):
        clauses, params = [], []
        if transaction_type in ("receipt", "payment"):
            clauses.append("transaction_type=?")
            params.append(transaction_type)
        if expense_only:
            clauses.append("expense_account_id IS NOT NULL AND expense_account_id<>''")
        if party_id:
            clauses.append("party_id=?")
            params.append(str(party_id))
        if start_date:
            clauses.append("transaction_date>=?")
            params.append(str(start_date))
        if end_date:
            clauses.append("transaction_date<=?")
            params.append(str(end_date))
        sql = """SELECT t.*,
                    CASE WHEN EXISTS(SELECT 1 FROM cash_transaction_lifecycle_events e WHERE e.transaction_id=t.id)
                         THEN (SELECT e.event_type FROM cash_transaction_lifecycle_events e
                               WHERE e.transaction_id=t.id ORDER BY e.occurred_at DESC,e.id DESC LIMIT 1)
                         ELSE (SELECT e.event_type FROM cash_transaction_lifecycle_events e
                               WHERE e.replacement_transaction_id=t.id ORDER BY e.occurred_at DESC,e.id DESC LIMIT 1)
                    END AS lifecycle_event_type,
                    CASE WHEN EXISTS(SELECT 1 FROM cash_transaction_lifecycle_events e WHERE e.transaction_id=t.id)
                         THEN t.id
                         ELSE (SELECT e.transaction_id FROM cash_transaction_lifecycle_events e
                               WHERE e.replacement_transaction_id=t.id ORDER BY e.occurred_at DESC,e.id DESC LIMIT 1)
                    END AS lifecycle_source_transaction_id,
                    CASE WHEN EXISTS(SELECT 1 FROM cash_transaction_lifecycle_events e WHERE e.transaction_id=t.id)
                         THEN (SELECT e.replacement_transaction_id FROM cash_transaction_lifecycle_events e
                               WHERE e.transaction_id=t.id ORDER BY e.occurred_at DESC,e.id DESC LIMIT 1)
                         ELSE t.id
                    END AS lifecycle_replacement_transaction_id
                   FROM cash_transactions t"""
        if clauses:
            clauses = [clause.replace("transaction_type", "t.transaction_type")
                       .replace("expense_account_id", "t.expense_account_id")
                       .replace("party_id", "t.party_id")
                       .replace("transaction_date", "t.transaction_date") for clause in clauses]
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY t.transaction_date DESC,t.created_at DESC,t.transaction_no DESC"
        if limit is not None:
            params.append(max(1, min(int(limit), 5000)))
            sql += " LIMIT ?"
        return [dict(row) for row in self.database.connection.execute(sql, params).fetchall()]

    def reverse_cash_transaction(self, transaction_id, jalali_date, gregorian_date, reason, actor_user_id,
                                 allow_unlinked_cheque_rollback=False, lifecycle_event_type="",
                                 lifecycle_reason=""):
        """Atomically reverse a cash/bank transaction and its linked ledger effect.

        Cheque-bearing transactions stay protected unless the dedicated cheque
        lifecycle explicitly authorizes rollback. The journal reversal, cash
        transaction state, owner-cost offset, and audit records share one DB
        transaction so a partial reversal cannot leave the books inconsistent.
        """
        transaction = self.get_cash_transaction(transaction_id)
        if not transaction or transaction["status"] != "posted":
            raise AccountingValidationError("فقط عملیات مالی قطعی و اصلاح‌نشده قابل اصلاح است.")
        self._assert_period_open(transaction.get("transaction_date"))
        has_cheque_component = any(
            str(item.get("component_type") or "").startswith("cheque_")
            for item in transaction.get("components", ())
        )
        if has_cheque_component and not allow_unlinked_cheque_rollback:
            raise AccountingValidationError(
                "سندی که شامل چک است، تا زمان تکمیل گردش اصلاح و ابطال چک از این مسیر قابل برگشت نیست."
            )
        if not str(reason or "").strip():
            raise AccountingValidationError("علت ثبت سند اصلاحی الزامی است.")
        try:
            datetime.strptime(str(gregorian_date), "%Y-%m-%d")
        except ValueError:
            raise AccountingValidationError("تاریخ سند اصلاحی معتبر نیست.")
        if not actor_user_id:
            raise AccountingValidationError("کاربر ثبت‌کننده مشخص نیست.")
        lifecycle_event_type = str(lifecycle_event_type or "").strip()
        if lifecycle_event_type:
            if lifecycle_event_type != "deleted":
                raise AccountingValidationError("نوع رویداد چرخهٔ سند برای این مسیر معتبر نیست.")
            self._require_system_owner(actor_user_id)
            if len(str(lifecycle_reason or reason or "").strip()) < 3:
                raise AccountingValidationError("ذکر دلیل حذف سند الزامی است.")
        original_journal = self.get_journal(transaction["journal_id"])
        if not original_journal or original_journal.get("status") != "posted":
            raise AccountingValidationError("سند دفترکل عملیات مالی پیدا نشد یا قطعی نیست.")

        now = _now_text()
        reversal_id = ""
        reversal_no = ""
        with self.database.transaction() as conn:
            current = conn.execute(
                "SELECT status,journal_id FROM cash_transactions WHERE id=?",
                (str(transaction_id),),
            ).fetchone()
            if not current or current["status"] != "posted":
                raise AccountingValidationError("وضعیت عملیات تغییر کرده است؛ فهرست را به‌روزرسانی کنید.")
            if str(current["journal_id"]) != str(original_journal["id"]):
                raise AccountingValidationError("ارتباط سند مالی تغییر کرده است؛ عملیات متوقف شد.")

            reversal_id, reversal_no = self._create_reversal_journal_in_transaction(
                conn, original_journal, jalali_date, gregorian_date, reason, actor_user_id,
            )
            updated = conn.execute(
                "UPDATE cash_transactions SET status='reversed',reversal_journal_id=?,reversed_at=?,"
                "reversed_by_user_id=?,reversal_reason=? WHERE id=? AND status='posted'",
                (reversal_id, now, str(actor_user_id), str(reason).strip(), str(transaction_id)),
            )
            if updated.rowcount != 1:
                raise AccountingValidationError("وضعیت عملیات مالی تغییر کرده است؛ هیچ تغییری اعمال نشد.")

            owner_cost = conn.execute(
                "SELECT * FROM accounting_owner_cost_deductions WHERE source_type='cash_expense' "
                "AND source_id=? ORDER BY revision_no DESC LIMIT 1",
                (str(transaction_id),),
            ).fetchone()
            if owner_cost and int(owner_cost["amount_minor"] or 0) > 0:
                conn.execute("""INSERT INTO accounting_owner_cost_deductions(
                    id,source_type,source_id,revision_no,party_id,party_name_snapshot,
                    consignment_id,consignment_no_snapshot,title_snapshot,amount_minor,
                    currency_code,document_date,jalali_date,journal_id,transaction_id,
                    created_at,created_by_user_id)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (_new_id(), "cash_expense", str(transaction_id), int(owner_cost["revision_no"]) + 1,
                     str(owner_cost["party_id"]), str(owner_cost["party_name_snapshot"]),
                     str(owner_cost["consignment_id"]), str(owner_cost["consignment_no_snapshot"]),
                     str(owner_cost["title_snapshot"]), -int(owner_cost["amount_minor"]),
                     str(owner_cost["currency_code"]), str(gregorian_date), str(jalali_date),
                     reversal_id, str(transaction_id), now, str(actor_user_id)))
            self._audit(conn, reversal_id, "", actor_user_id, "cash_transaction.reversed",
                        {"transaction_id": transaction_id, "transaction_no": transaction["transaction_no"],
                         "reversal_journal_no": reversal_no, "reason": str(reason).strip()})
            if lifecycle_event_type == "deleted":
                after_snapshot = {
                    "status": "deleted", "ledger_status": "reversed",
                    "reversed_at": now, "reversed_by_user_id": str(actor_user_id),
                    "reversal_journal_id": reversal_id, "reversal_journal_no": reversal_no,
                    "reason": str(lifecycle_reason or reason).strip(),
                }
                self._insert_cash_lifecycle_event(
                    conn, transaction_id, "deleted", actor_user_id, now,
                    reason=str(lifecycle_reason or reason).strip(),
                    before=self._cash_transaction_lifecycle_snapshot(transaction),
                    after=after_snapshot,
                )
        return self.get_cash_transaction(transaction_id)

    def delete_cash_transaction(self, transaction_id, jalali_date, gregorian_date,
                                reason, actor_user_id):
        """Logically delete a receipt/payment, reversing its ledger effect but retaining its chain."""
        self._require_system_owner(actor_user_id)
        transaction = self.get_cash_transaction(transaction_id)
        if not transaction:
            raise AccountingValidationError("سند دریافت/پرداخت موردنظر پیدا نشد.")
        if transaction.get("status") != "posted":
            raise AccountingValidationError("این سند قبلاً غیرفعال شده است و دوباره قابل حذف نیست.")
        reason_text = str(reason or "").strip()
        if len(reason_text) < 3:
            raise AccountingValidationError("دلیل حذف باید حداقل سه نویسه داشته باشد.")
        if any(str(item.get("component_type") or "").startswith("cheque_")
               for item in transaction.get("components", ())):
            raise AccountingValidationError(
                "این سند دارای گردش چک است. برای جلوگیری از ناسازگاری وضعیت چک، ابتدا گردش چک باید از مسیر تخصصی تعیین تکلیف شود؛ حذف عمومی انجام نشد."
            )
        return self.reverse_cash_transaction(
            transaction_id, jalali_date, gregorian_date,
            "حذف منطقی سند دریافت/پرداخت: {}".format(reason_text), actor_user_id,
            allow_unlinked_cheque_rollback=False,
            lifecycle_event_type="deleted", lifecycle_reason=reason_text,
        )

    def _cash_transaction_revision_payload(self, transaction, changes):
        """Rebuild a posted transaction payload without silently losing its allocations or components."""
        data = dict(changes or {})
        payload = {
            "transaction_type": str(transaction.get("transaction_type") or ""),
            "party_role": str(transaction.get("party_role") or ""),
            "party_id": str(transaction.get("party_id") or ""),
            "financial_account_id": str(transaction.get("financial_account_id") or ""),
            "amount_minor": int(transaction.get("amount_minor") or 0),
            "currency_code": str(transaction.get("currency_code") or "").upper(),
            "jalali_date": str(data.get("jalali_date") or transaction.get("jalali_date") or ""),
            "gregorian_date": str(data.get("gregorian_date") or transaction.get("transaction_date") or ""),
            "method_code": str(transaction.get("method_code") or "other"),
            "reference_no": str(data.get("reference_no", transaction.get("reference_no")) or "").strip(),
            "description": str(data.get("description", transaction.get("description")) or "").strip(),
            "expense_account_id": str(transaction.get("expense_account_id") or ""),
            "components": [], "allocations": [], "owner_allocations": [],
            "allow_unallocated_advance": True,
        }
        journal = transaction.get("journal") or {}
        codes = {str(line.get("account_code") or "") for line in journal.get("lines", ())}
        if payload["transaction_type"] == "receipt":
            payload["payment_target"] = "supplier"  # unused for receipts
        elif payload["expense_account_id"]:
            payload["payment_target"] = "expense"
        elif "2200" in codes or payload["party_role"] == "cargo_owner":
            payload["payment_target"] = "cargo_owner"
        elif "1190" in codes:
            payload["payment_target"] = "party_advance"
        else:
            payload["payment_target"] = "supplier"

        for item in transaction.get("components", ()):
            component_type = str(item.get("component_type") or "")
            if component_type.startswith("cheque_"):
                raise AccountingValidationError(
                    "ویرایش سند دارای چک از این مسیر امن نیست؛ گردش چک باید از مسیر تخصصی اصلاح شود."
                )
            payload["components"].append({
                "component_type": component_type,
                "amount_minor": int(item.get("amount_minor") or 0),
                "financial_account_id": str(item.get("financial_account_id") or ""),
                "cheque_id": str(item.get("cheque_id") or ""),
                "cheque_number_snapshot": str(item.get("cheque_number_snapshot") or ""),
                "bank_name_snapshot": str(item.get("bank_name_snapshot") or ""),
                "sayadi_id_snapshot": str(item.get("sayadi_id_snapshot") or ""),
            })
        for item in transaction.get("allocations", ()):
            payload["allocations"].append({
                "allocation_type": str(item.get("allocation_type") or ""),
                "document_id": str(item.get("document_id") or ""),
                "document_no_snapshot": str(item.get("document_no_snapshot") or ""),
                "amount_minor": int(item.get("amount_minor") or 0),
                "party_id": str(item.get("party_id") or transaction.get("party_id") or ""),
                "party_name_snapshot": str(item.get("party_name_snapshot") or transaction.get("party_name_snapshot") or ""),
            })
        for item in transaction.get("owner_allocations", ()):
            payload["owner_allocations"].append({
                key: item.get(key) for key in (
                    "commission_entry_id", "invoice_id", "consignment_id", "amount_minor",
                    "source_payable_cap_minor", "invoice_no_snapshot",
                    "source_document_no_snapshot", "party_id", "party_name_snapshot",
                )
            })
        owner_cost = transaction.get("owner_cost_deduction") or {}
        if int(owner_cost.get("amount_minor") or 0) > 0:
            payload["owner_cost_deduction"] = {
                "party_id": owner_cost.get("party_id"),
                "consignment_id": owner_cost.get("consignment_id"),
                "consignment_no_snapshot": owner_cost.get("consignment_no_snapshot"),
                "title_snapshot": owner_cost.get("title_snapshot") or transaction.get("description") or "هزینه دیگر",
                "amount_minor": int(owner_cost.get("amount_minor") or 0),
            }

        try:
            requested_amount = self._minor(data.get("amount_minor", transaction.get("amount_minor")))
        except Exception:
            raise AccountingValidationError("مبلغ جدید سند معتبر نیست.")
        old_amount = int(transaction.get("amount_minor") or 0)
        if requested_amount <= 0:
            raise AccountingValidationError("مبلغ سند باید بیشتر از صفر باشد.")
        explicit_components = data.get("components")
        if requested_amount != old_amount:
            if (payload["allocations"] or payload["owner_allocations"]
                    or int(owner_cost.get("amount_minor") or 0) > 0):
                raise AccountingValidationError(
                    "برای این سند تخصیص فاکتور، ریزتخصیص صاحب بار یا کسر هزینه ثبت شده است؛ تغییر مبلغ از این پنجره مجاز نیست. ابتدا وابستگی‌ها باید به‌صورت تخصصی اصلاح شوند."
                )
        if explicit_components is not None:
            original_components = payload["components"]
            if not original_components or len(explicit_components) != len(original_components):
                raise AccountingValidationError("ساختار اجزای سند قابل تغییر یا حذف از این پنجره نیست.")
            revised_components = []
            for index, (source, revised) in enumerate(zip(original_components, explicit_components)):
                revised = dict(revised or {})
                if (str(revised.get("component_type") or "") != str(source.get("component_type") or "")
                        or str(revised.get("financial_account_id") or "") != str(source.get("financial_account_id") or "")):
                    raise AccountingValidationError("نوع جزء و حساب مالی آن باید مانند سند اصلی باقی بماند.")
                try:
                    component_amount = self._minor(revised.get("amount_minor"))
                except Exception:
                    raise AccountingValidationError("مبلغ یکی از اجزای سند معتبر نیست.")
                if component_amount <= 0:
                    raise AccountingValidationError("مبلغ هر جزء باید بیشتر از صفر باشد.")
                component = dict(source)
                component["amount_minor"] = component_amount
                revised_components.append(component)
            if sum(int(item["amount_minor"]) for item in revised_components) != requested_amount:
                raise AccountingValidationError("جمع اجزای دریافت/پرداخت باید دقیقاً با مبلغ کل سند برابر باشد.")
            payload["components"] = revised_components
        elif requested_amount != old_amount and payload["components"]:
            source_total = sum(int(row["amount_minor"]) for row in payload["components"])
            if source_total <= 0 or requested_amount < len(payload["components"]):
                raise AccountingValidationError("مبلغ جدید برای حفظ ساختار اجزای این سند کافی نیست.")
            scaled = []
            remaining = requested_amount
            for index, component in enumerate(payload["components"]):
                if index == len(payload["components"]) - 1:
                    part = remaining
                else:
                    part = max(1, (int(component["amount_minor"]) * requested_amount) // source_total)
                    remaining -= part
                component = dict(component)
                component["amount_minor"] = part
                scaled.append(component)
            if any(int(item["amount_minor"]) <= 0 for item in scaled) or sum(
                    int(item["amount_minor"]) for item in scaled) != requested_amount:
                raise AccountingValidationError("تقسیم مبلغ جدید بین اجزای سند ایمن نیست؛ مبلغ را اصلاح کنید.")
            payload["components"] = scaled
        payload["amount_minor"] = requested_amount
        return payload

    def edit_cash_transaction(self, transaction_id, changes, reason, actor_user_id):
        """Correct a posted receipt/payment by reversing it and posting a linked replacement."""
        self._require_system_owner(actor_user_id)
        original = self.get_cash_transaction(transaction_id)
        if not original:
            raise AccountingValidationError("سند دریافت/پرداخت موردنظر پیدا نشد.")
        if original.get("status") != "posted":
            raise AccountingValidationError("فقط سند فعال قابل ویرایش است؛ سابقهٔ قبلی همچنان قابل مشاهده است.")
        reason_text = str(reason or "").strip()
        if len(reason_text) < 3:
            raise AccountingValidationError("دلیل ویرایش باید حداقل سه نویسه داشته باشد.")
        payload = self._cash_transaction_revision_payload(original, changes)
        _validated_accounting_dates(payload.get("jalali_date"), payload.get("gregorian_date"))
        self._assert_period_open(original.get("transaction_date"))
        before_snapshot = self._cash_transaction_lifecycle_snapshot(original)
        today_gregorian = date.today().isoformat()
        from rasme_kasebi_persian.core.jalali import gregorian_to_jalali
        today_jalali_tuple = gregorian_to_jalali(date.today())
        today_jalali = "{:04d}/{:02d}/{:02d}".format(*today_jalali_tuple)
        self.reverse_cash_transaction(
            transaction_id, today_jalali, today_gregorian,
            "اصلاح و جایگزینی سند دریافت/پرداخت: {}".format(reason_text), actor_user_id,
        )
        try:
            replacement = self.record_cash_transaction(payload, actor_user_id)
        except Exception as replacement_error:
            # Best-effort recovery under a new immutable document identity. This
            # avoids leaving an otherwise valid source dormant merely because a
            # requested revision failed its final posting checks.
            restoration = None
            restoration_error = None
            try:
                restoration_payload = self._cash_transaction_revision_payload(original, {})
                restoration = self.record_cash_transaction(restoration_payload, actor_user_id)
            except Exception as exc:
                restoration_error = exc
            now = _now_text()
            after_snapshot = {
                "status": "edit_failed",
                "replacement_error": str(replacement_error),
                "restoration_transaction_id": (restoration or {}).get("id", ""),
                "restoration_transaction_no": (restoration or {}).get("transaction_no", ""),
                "restoration_error": str(restoration_error) if restoration_error else "",
            }
            with self.database.transaction() as conn:
                self._insert_cash_lifecycle_event(
                    conn, transaction_id, "edit_failed", actor_user_id, now,
                    reason=reason_text,
                    replacement_transaction_id=(restoration or {}).get("id", ""),
                    before=before_snapshot, after=after_snapshot,
                )
            if restoration:
                raise AccountingValidationError(
                    "نسخهٔ درخواستی ثبت نشد، اما برای جلوگیری از غیرفعال‌ماندن ناخواستهٔ عملیات، همان سند با شمارهٔ جدید {} بازیابی شد. خطای نسخهٔ درخواستی: {}".format(
                        restoration.get("transaction_no", ""), replacement_error)
                )
            raise AccountingValidationError(
                "نسخهٔ جایگزین و بازیابی خودکار ثبت نشد. سند اصلی برای حفظ سابقه پاک نشده، اما اثر فعال آن برگشت خورده است؛ قبل از ادامه وضعیت دفترکل بررسی شود. خطا: {} | خطای بازیابی: {}".format(
                    replacement_error, restoration_error)
            )

        now = _now_text()
        after_snapshot = self._cash_transaction_lifecycle_snapshot(replacement)
        after_snapshot["replaces_transaction_id"] = str(transaction_id)
        with self.database.transaction() as conn:
            self._insert_cash_lifecycle_event(
                conn, transaction_id, "edited", actor_user_id, now,
                reason=reason_text, replacement_transaction_id=replacement.get("id", ""),
                before=before_snapshot, after=after_snapshot,
            )
        return {"original": self.get_cash_transaction(transaction_id),
                "replacement": self.get_cash_transaction(replacement["id"])}

    def validate_journal(self, journal_id):
        journal = self.get_journal(journal_id)
        if not journal:
            raise AccountingValidationError("سند حسابداری پیدا نشد.")
        lines = journal["lines"]
        if len(lines) < 2:
            raise AccountingValidationError("سند حسابداری حداقل به دو ردیف نیاز دارد.")
        debit = sum(int(line["debit_minor"]) for line in lines)
        credit = sum(int(line["credit_minor"]) for line in lines)
        if debit <= 0 or debit != credit:
            raise AccountingValidationError("جمع بدهکار و بستانکار سند باید برابر و بزرگ‌تر از صفر باشد.")
        return {"debit_minor": debit, "credit_minor": credit, "line_count": len(lines), "is_balanced": True}

    def post_journal(self, journal_id, actor_user_id, nonnegative_account_ids=None):
        if not actor_user_id:
            raise AccountingValidationError("کاربر قطعی‌کننده سند مشخص نیست.")
        with self.database.transaction() as conn:
            row = conn.execute("SELECT * FROM accounting_journals WHERE id=?", (journal_id,)).fetchone()
            if not row:
                raise AccountingValidationError("سند حسابداری پیدا نشد.")
            if row["status"] != "draft":
                raise AccountingValidationError("این سند قبلاً قطعی شده یا قابل قطعی‌سازی نیست.")
            # A draft created before year-end must not become a posted historical
            # transaction after its fiscal period has been manually closed.
            self._assert_period_open(row["gregorian_date"])
            lines = conn.execute("""SELECT l.*,a.is_active,a.is_postable,a.required_party_role,a.allow_any_party
                FROM accounting_journal_lines l JOIN chart_of_accounts a ON a.id=l.account_id
                WHERE l.journal_id=? ORDER BY l.line_no""", (journal_id,)).fetchall()
            if len(lines) < 2:
                raise AccountingValidationError("سند حسابداری حداقل به دو ردیف نیاز دارد.")
            debit = sum(int(line["debit_minor"]) for line in lines)
            credit = sum(int(line["credit_minor"]) for line in lines)
            if debit <= 0 or debit != credit:
                raise AccountingValidationError("جمع بدهکار و بستانکار سند باید برابر و بزرگ‌تر از صفر باشد.")
            allow_inactive_history = row["source_type"] == "reversal"
            for line in lines:
                if (not line["is_active"] and not allow_inactive_history) or not line["is_postable"]:
                    raise AccountingValidationError("یکی از حساب‌های سند غیرفعال یا غیرقابل ثبت شده است.")
                requires_party = bool(line["required_party_role"] or line["allow_any_party"])
                if requires_party and not line["party_id"]:
                    raise AccountingValidationError("یکی از ردیف‌های تفصیلی فاقد شخص است.")
                if requires_party and self.party_service:
                    party = self.party_service.get_party(line["party_id"])
                    if not party:
                        raise AccountingValidationError("شخص تفصیلی یکی از ردیف‌ها در دفتر اشخاص پیدا نمی‌شود.")
                    if not allow_inactive_history and (
                            not party.get("is_active") or
                            (line["required_party_role"] and line["required_party_role"] not in party.get("roles", ())) or
                            (line["allow_any_party"] and not party.get("roles"))):
                        raise AccountingValidationError("شخص تفصیلی یکی از ردیف‌ها غیرفعال شده یا نقش لازم را ندارد.")
            # This guard is evaluated while BEGIN IMMEDIATE is holding the ledger
            # write lock. It prevents a concurrent posting from consuming the
            # same bank balance between a UI pre-check and this journal posting.
            protected_ids = tuple(sorted({str(value) for value in (nonnegative_account_ids or ()) if str(value)}))
            for protected_id in protected_ids:
                account_row = conn.execute(
                    "SELECT normal_side FROM chart_of_accounts WHERE id=?", (protected_id,)
                ).fetchone()
                if not account_row:
                    raise AccountingValidationError("حساب بانکی محافظت‌شده در کدینگ حسابداری پیدا نشد.")
                current_row = conn.execute(
                    "SELECT COALESCE(SUM(l.debit_minor),0) AS debit_minor, "
                    "COALESCE(SUM(l.credit_minor),0) AS credit_minor "
                    "FROM accounting_journal_lines l JOIN accounting_journals j ON j.id=l.journal_id "
                    "WHERE l.account_id=? AND j.status='posted' AND j.currency_code=?",
                    (protected_id, str(row["currency_code"])),
                ).fetchone()
                pending_debit = sum(int(line["debit_minor"] or 0) for line in lines
                                    if str(line["account_id"]) == protected_id)
                pending_credit = sum(int(line["credit_minor"] or 0) for line in lines
                                     if str(line["account_id"]) == protected_id)
                normal_side = str(account_row["normal_side"] or "debit")
                if normal_side == "debit":
                    current_balance = int(current_row["debit_minor"]) - int(current_row["credit_minor"])
                    pending_delta = pending_debit - pending_credit
                else:
                    current_balance = int(current_row["credit_minor"]) - int(current_row["debit_minor"])
                    pending_delta = pending_credit - pending_debit
                if current_balance + pending_delta < 0:
                    raise AccountingValidationError(
                        "موجودی حساب بانکی برای پاس شدن چک کافی نیست؛ ابتدا موجودی همین حساب را تأمین کنید."
                    )
            now = _now_text()
            conn.execute("UPDATE accounting_journals SET status='posted',posted_at=?,posted_by_user_id=?,updated_at=?,updated_by_user_id=? WHERE id=?",
                         (now, str(actor_user_id), now, str(actor_user_id), journal_id))
            self._audit(conn, journal_id, "", actor_user_id, "journal.posted",
                         {"debit_minor": debit, "credit_minor": credit, "line_count": len(lines)})
        return self.get_journal(journal_id)

    def reverse_journal(self, journal_id, jalali_date, gregorian_date, reason, actor_user_id):
        original = self.get_journal(journal_id)
        if not original or original["status"] != "posted":
            raise AccountingValidationError("فقط سند قطعی را می‌توان با سند اصلاحی اصلاح کرد.")
        self._assert_period_open(original.get("gregorian_date"))
        # The correction itself must also be dated in an open period.
        self._assert_period_open(gregorian_date)
        if not reason or not str(reason).strip():
            raise AccountingValidationError("علت ثبت سند اصلاحی الزامی است.")
        try:
            datetime.strptime(str(gregorian_date), "%Y-%m-%d")
        except ValueError:
            raise AccountingValidationError("تاریخ میلادی سند اصلاحی معتبر نیست.")
        if not actor_user_id:
            raise AccountingValidationError("کاربر ثبت‌کننده مشخص نیست.")
        existing = self.database.connection.execute(
            "SELECT * FROM accounting_journals WHERE reversal_of_journal_id=?", (journal_id,)
        ).fetchone()
        if existing:
            raise AccountingValidationError("برای این سند قبلاً سند اصلاحی ثبت شده است.")
        reversal_id = _new_id()
        now = _now_text()
        with self.database.transaction() as conn:
            duplicate = conn.execute(
                "SELECT journal_no FROM accounting_journals WHERE reversal_of_journal_id=?", (journal_id,)
            ).fetchone()
            if duplicate:
                raise AccountingValidationError("برای این سند قبلاً سند اصلاحی ثبت شده است.")
            seq = int(conn.execute("SELECT next_number FROM accounting_sequences WHERE sequence_key='journal'").fetchone()[0])
            journal_no = "GL-{:08d}".format(seq)
            conn.execute("UPDATE accounting_sequences SET next_number=? WHERE sequence_key='journal'", (seq + 1,))
            conn.execute("""INSERT INTO accounting_journals(
                id,journal_no,jalali_date,gregorian_date,description,source_module,source_type,
                source_id,source_document_no_snapshot,currency_code,status,idempotency_key,
                reversal_of_journal_id,created_at,created_by_user_id,updated_at,updated_by_user_id)
                VALUES(?,?,?,?,?,'accounting','reversal',?,?,?,'draft',NULL,?,?,?,?,?)""",
                (reversal_id, journal_no, str(jalali_date), str(gregorian_date),
                 "سند اصلاحی مرتبط با سند {}: {}".format(original["journal_no"], str(reason).strip()),
                 journal_id, original["journal_no"], original["currency_code"], journal_id,
                 now, str(actor_user_id), now, str(actor_user_id)))
            inverse_lines = []
            for line in original["lines"]:
                inverse_lines.append({
                    "account_id": line["account_id"], "party_id": line["party_id"],
                    "party_name_snapshot": line["party_name_snapshot"],
                    "description": "اصلاح اثر ردیف: " + line["description"],
                    "debit_minor": int(line["credit_minor"]),
                    "credit_minor": int(line["debit_minor"]),
                    "source_line_id": line["source_line_id"], "consignment_id": line["consignment_id"],
                    "cargo_mark_snapshot": line["cargo_mark_snapshot"],
                })
            self._insert_lines(
                conn, reversal_id, original["currency_code"], inverse_lines,
                allow_inactive_accounts=True, allow_inactive_parties=True,
            )
            self._audit(conn, reversal_id, "", actor_user_id, "journal.reversal_draft_created",
                         {"reverses": journal_id, "reason": str(reason).strip()})
            # Post inside this same transaction after verifying the mirror.
            lines = conn.execute("SELECT debit_minor,credit_minor FROM accounting_journal_lines WHERE journal_id=?",
                                 (reversal_id,)).fetchall()
            debit = sum(int(row[0]) for row in lines)
            credit = sum(int(row[1]) for row in lines)
            if debit != credit or debit <= 0:
                raise AccountingValidationError("سند اصلاحی از نظر جمع بدهکار و بستانکار متوازن نیست.")
            conn.execute("UPDATE accounting_journals SET status='posted',posted_at=?,posted_by_user_id=?,updated_at=?,updated_by_user_id=? WHERE id=?",
                         (now, str(actor_user_id), now, str(actor_user_id), reversal_id))
            self._audit(conn, reversal_id, "", actor_user_id, "journal.reversal_posted",
                         {"reverses": journal_id, "debit_minor": debit, "credit_minor": credit})
        return self.get_journal(reversal_id)

    def get_journal(self, journal_id):
        row = self.database.connection.execute(
            "SELECT * FROM accounting_journals WHERE id=?", (str(journal_id),)
        ).fetchone()
        if not row:
            return None
        result = dict(row)
        result["lines"] = [dict(item) for item in self.database.connection.execute(
            "SELECT l.*,a.account_code,a.account_name,a.account_type,a.normal_side,a.required_party_role "
            "FROM accounting_journal_lines l JOIN chart_of_accounts a ON a.id=l.account_id "
            "WHERE l.journal_id=? ORDER BY l.line_no", (str(journal_id),)
        ).fetchall()]
        return result

    def find_invoice_journal_for_chain_purge(self, document_type, invoice_id):
        """Find the active root/revision journal for an owner-confirmed invoice-chain purge.

        This is a read-only service boundary. It deliberately considers only the
        invoice's own posted source journal, not tax, valuation, cash, or other
        dependent journals; the purge service expands those dependencies itself.
        """
        document_type = str(document_type or "").strip()
        invoice_id = str(invoice_id or "").strip()
        mapping = {
            "sales_invoice": ("sales", ("receivable_invoice", "receivable_invoice_revision")),
            "purchase_invoice": ("purchases", ("payable_invoice", "payable_invoice_revision")),
        }
        if document_type not in mapping or not invoice_id:
            raise AccountingValidationError("نوع و شناسهٔ فاکتور برای بررسی زنجیره معتبر نیست.")
        module, source_types = mapping[document_type]
        placeholders = ",".join("?" for _ in source_types)
        row = self.database.connection.execute(
            """SELECT j.id,j.journal_no,j.source_module,j.source_type,j.source_id,j.status,
                      j.gregorian_date,j.created_at
               FROM accounting_journals j
               WHERE j.source_module=? AND j.source_id=?
                 AND j.source_type IN ({}) AND j.status='posted'
                 AND NOT EXISTS (
                     SELECT 1 FROM accounting_journals r WHERE r.reversal_of_journal_id=j.id
                 )
               ORDER BY j.gregorian_date DESC,j.created_at DESC,j.id DESC LIMIT 1""".format(placeholders),
            (module, invoice_id) + tuple(source_types),
        ).fetchone()
        return dict(row) if row else None

    def find_journal_by_idempotency_key(self, idempotency_key):
        """Return the journal identity/status for a stable idempotency key.

        This is a safe read-only service boundary for UI code. Callers must not
        reach through a module-gated service proxy to ``database.connection``
        merely to inspect whether an operation has already been posted.
        """
        key = str(idempotency_key or "").strip()
        if not key:
            raise AccountingValidationError("کلید جلوگیری از ثبت تکراری سند مشخص نیست.")
        row = self.database.connection.execute(
            "SELECT id,status,source_module,source_type,source_id,currency_code "
            "FROM accounting_journals WHERE idempotency_key=?", (key,)
        ).fetchone()
        return dict(row) if row else None

    def list_journals(self, status=None, currency=None, start_date=None, end_date=None, limit=500):
        clauses = []
        params = []
        if status:
            clauses.append("status=?")
            params.append(str(status))
        if currency:
            if currency not in CURRENCIES:
                raise AccountingValidationError("واحد پول نامعتبر است.")
            clauses.append("currency_code=?")
            params.append(currency)
        if start_date:
            clauses.append("gregorian_date>=?")
            params.append(str(start_date))
        if end_date:
            clauses.append("gregorian_date<=?")
            params.append(str(end_date))
        sql = "SELECT * FROM accounting_journals"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY gregorian_date DESC,created_at DESC,journal_no DESC LIMIT ?"
        params.append(max(1, min(int(limit), 5000)))
        return [dict(row) for row in self.database.connection.execute(sql, params).fetchall()]

    def get_account_statement(self, account_id, currency, start_date=None, end_date=None, limit=5000):
        """Return a chronological, running-balance statement for one ledger account.

        Balances are calculated from posted journal lines only.  The opening
        balance is the account's normal-side balance immediately before
        ``start_date``; when no start date is supplied, the statement starts
        from zero and includes the complete posted history.
        """
        if currency not in CURRENCIES:
            raise AccountingValidationError("واحد پول نامعتبر است.")
        account = self.get_account(account_id)
        if not account:
            raise AccountingValidationError("حساب دفترکل برای تهیه گردش پیدا نشد.")
        start_value = str(start_date or "").strip()
        end_value = str(end_date or "").strip()
        try:
            if start_value:
                date.fromisoformat(start_value)
            if end_value:
                date.fromisoformat(end_value)
        except ValueError:
            raise AccountingValidationError("محدوده تاریخ گردش حساب معتبر نیست.")
        if start_value and end_value and start_value > end_value:
            raise AccountingValidationError("تاریخ شروع نباید بعد از تاریخ پایان باشد.")

        opening_balance = 0
        if start_value:
            previous_day = (date.fromisoformat(start_value) - timedelta(days=1)).isoformat()
            opening = self.get_account_balance(
                str(account_id), currency, end_date=previous_day,
            )
            opening_balance = int(opening.get("normal_balance_minor") or 0)

        clauses = ["l.account_id=?", "j.status='posted'", "j.currency_code=?"]
        params = [str(account_id), currency]
        if start_value:
            clauses.append("j.gregorian_date>=?")
            params.append(start_value)
        if end_value:
            clauses.append("j.gregorian_date<=?")
            params.append(end_value)
        sql = (
            "SELECT j.id AS journal_id,j.journal_no,j.jalali_date,j.gregorian_date,j.description AS journal_description, "
            "j.source_module,j.source_type,j.source_id,j.source_document_no_snapshot,j.created_at, "
            "j.created_by_user_id,j.posted_at,j.posted_by_user_id, "
            "l.id AS journal_line_id,l.line_no,l.party_id,l.party_name_snapshot,l.description AS line_description, "
            "l.debit_minor,l.credit_minor, "
            "t.transaction_no AS cash_transaction_no,t.transaction_type AS cash_transaction_type, "
            "t.method_code AS cash_transaction_method_code, "
            "t.reference_no AS cash_transaction_reference_no, "
            "t.description AS cash_transaction_description,t.party_name_snapshot AS cash_party_name_snapshot, "
            "t.party_id AS cash_transaction_party_id,t.expense_account_id AS cash_transaction_expense_account_id, "
            "ea.account_name AS cash_transaction_expense_account_title, "
            "t.created_at AS cash_transaction_created_at,t.created_by_user_id AS cash_transaction_created_by_user_id "
            "FROM accounting_journal_lines l "
            "JOIN accounting_journals j ON j.id=l.journal_id "
            "LEFT JOIN cash_transactions t ON t.journal_id=j.id "
            "LEFT JOIN chart_of_accounts ea ON ea.id=t.expense_account_id "
            "WHERE " + " AND ".join(clauses) +
            " ORDER BY j.gregorian_date,j.created_at,j.journal_no,l.line_no LIMIT ?"
        )
        params.append(max(1, min(int(limit), 20000)))
        rows = self.database.connection.execute(sql, params).fetchall()
        # Aggregate totals independently of the display-row cap, so report
        # summaries and final balances remain accurate even for long histories.
        aggregate_sql = (
            "SELECT COUNT(*) AS row_count, "
            "COALESCE(SUM(l.debit_minor),0) AS debit_total_minor, "
            "COALESCE(SUM(l.credit_minor),0) AS credit_total_minor, "
            "COALESCE(SUM(CASE WHEN j.source_type<>'opening_balance' THEN l.debit_minor ELSE 0 END),0) AS movement_debit_minor, "
            "COALESCE(SUM(CASE WHEN j.source_type<>'opening_balance' THEN l.credit_minor ELSE 0 END),0) AS movement_credit_minor "
            "FROM accounting_journal_lines l JOIN accounting_journals j ON j.id=l.journal_id "
            "WHERE " + " AND ".join(clauses)
        )
        aggregate = self.database.connection.execute(aggregate_sql, params[:-1]).fetchone()
        debit_total = int(aggregate["debit_total_minor"] or 0)
        credit_total = int(aggregate["credit_total_minor"] or 0)
        movement_debit = int(aggregate["movement_debit_minor"] or 0)
        movement_credit = int(aggregate["movement_credit_minor"] or 0)
        normal_side = str(account.get("normal_side") or "debit")
        net_movement = (debit_total - credit_total) if normal_side == "debit" else (credit_total - debit_total)
        closing_balance = opening_balance + net_movement
        running = opening_balance
        result_rows = []
        for row in rows:
            item = dict(row)
            debit = int(item.get("debit_minor") or 0)
            credit = int(item.get("credit_minor") or 0)
            running += (debit - credit) if normal_side == "debit" else (credit - debit)
            item["running_balance_minor"] = running
            result_rows.append(item)

        # Add the counterpart journal lines in bounded batches. This allows
        # cash/bank reports to explain *why* money moved (expense account,
        # supplier/customer/owner and linked document) without N+1 queries.
        journal_ids = sorted({str(item.get("journal_id") or "") for item in result_rows if item.get("journal_id")})
        counterpart_map = {}
        for start in range(0, len(journal_ids), 350):
            batch = journal_ids[start:start + 350]
            placeholders = ",".join("?" for _ in batch)
            counterpart_rows = self.database.connection.execute(
                "SELECT l.journal_id,l.id AS journal_line_id,l.account_id, "
                "COALESCE(NULLIF(l.account_name_snapshot,''),a.account_name) AS account_name_snapshot, "
                "a.account_type,l.party_id,l.party_name_snapshot,l.description AS line_description, "
                "l.debit_minor,l.credit_minor "
                "FROM accounting_journal_lines l JOIN chart_of_accounts a ON a.id=l.account_id "
                "WHERE l.journal_id IN ({}) ORDER BY l.journal_id,l.line_no".format(placeholders), batch,
            ).fetchall()
            for counterpart_row in counterpart_rows:
                value = dict(counterpart_row)
                counterpart_map.setdefault(str(value.get("journal_id") or ""), []).append(value)
        for item in result_rows:
            current_line_id = str(item.get("journal_line_id") or "")
            item["counterpart_lines"] = tuple(
                dict(line) for line in counterpart_map.get(str(item.get("journal_id") or ""), ())
                if str(line.get("journal_line_id") or "") != current_line_id
            )
        return {
            "account": account,
            "currency_code": currency,
            "normal_side": normal_side,
            "opening_balance_minor": opening_balance,
            "debit_total_minor": debit_total,
            "credit_total_minor": credit_total,
            "movement_debit_minor": movement_debit,
            "movement_credit_minor": movement_credit,
            "closing_balance_minor": closing_balance,
            "rows": result_rows,
            "truncated": int(aggregate["row_count"] or 0) > len(result_rows),
        }

    def find_account_statement_rows_by_movements(self, account_id, currency,
                                                  movement_keys, limit=20000):
        """Find posted account-ledger rows with exact amount/direction keys.

        Unlike a statement-period query, this lookup intentionally searches
        the account's full posted history.  It is used only as review evidence
        when a bank movement may have been recorded against another bank
        account.  Amounts and directions are narrowed in SQL so the UI does
        not need to load an entire ledger to discover a possible duplicate.

        ``movement_keys`` is an iterable of ``(direction, amount_minor)``
        pairs where direction is ``inflow`` or ``outflow``.  Returned rows
        retain the source-voucher and counterpart-line context expected by
        bank reconciliation.  No accounting data is changed.
        """
        if currency not in CURRENCIES:
            raise AccountingValidationError("واحد پول نامعتبر است.")
        account = self.get_account(account_id)
        if not account:
            raise AccountingValidationError("حساب دفترکل برای جست‌وجوی سابقه پیدا نشد.")

        amounts = {"inflow": set(), "outflow": set()}
        for item in movement_keys or ():
            try:
                direction, raw_amount = item
                direction = str(direction or "")
                amount = int(raw_amount or 0)
            except (TypeError, ValueError):
                continue
            if direction in amounts and amount > 0:
                amounts[direction].add(amount)
        if not amounts["inflow"] and not amounts["outflow"]:
            return []

        select_sql = (
            "SELECT j.id AS journal_id,j.journal_no,j.jalali_date,j.gregorian_date,"
            "j.description AS journal_description,j.source_module,j.source_type,j.source_id,"
            "j.source_document_no_snapshot,j.created_at,j.created_by_user_id,j.posted_at,"
            "j.posted_by_user_id,l.id AS journal_line_id,l.line_no,l.party_id,"
            "l.party_name_snapshot,l.description AS line_description,l.debit_minor,l.credit_minor,"
            "t.transaction_no AS cash_transaction_no,t.transaction_type AS cash_transaction_type,"
            "t.method_code AS cash_transaction_method_code,t.reference_no AS cash_transaction_reference_no,"
            "t.description AS cash_transaction_description,t.party_name_snapshot AS cash_party_name_snapshot,"
            "t.party_id AS cash_transaction_party_id,t.expense_account_id AS cash_transaction_expense_account_id,"
            "ea.account_name AS cash_transaction_expense_account_title,"
            "t.created_at AS cash_transaction_created_at,t.created_by_user_id AS cash_transaction_created_by_user_id "
            "FROM accounting_journal_lines l "
            "JOIN accounting_journals j ON j.id=l.journal_id "
            "LEFT JOIN cash_transactions t ON t.journal_id=j.id "
            "LEFT JOIN chart_of_accounts ea ON ea.id=t.expense_account_id "
        )
        max_rows = max(1, min(int(limit), 20000))
        active_directions = [direction for direction in ("inflow", "outflow")
                             if amounts[direction]]
        direction_limit = max(1, max_rows // max(1, len(active_directions)))
        result_rows = []
        # Keep each IN clause well below SQLite's historic 999-variable cap.
        for direction in ("inflow", "outflow"):
            direction_rows = 0
            values = sorted(amounts[direction], reverse=True)
            for offset in range(0, len(values), 400):
                chunk = values[offset:offset + 400]
                if direction == "inflow":
                    condition = "l.debit_minor>l.credit_minor AND l.debit_minor IN ({})".format(
                        ",".join("?" for _ in chunk))
                else:
                    condition = "l.credit_minor>=l.debit_minor AND l.credit_minor IN ({})".format(
                        ",".join("?" for _ in chunk))
                sql = select_sql + (
                    "WHERE l.account_id=? AND j.status='posted' AND j.currency_code=? AND (" +
                    condition + ") ORDER BY j.gregorian_date DESC,j.created_at DESC,"
                    "j.journal_no DESC,l.line_no LIMIT ?"
                )
                remaining = direction_limit - direction_rows
                if remaining <= 0:
                    break
                params = [str(account_id), currency] + chunk + [remaining]
                found_rows = [dict(row) for row in
                              self.database.connection.execute(sql, params).fetchall()]
                result_rows.extend(found_rows)
                direction_rows += len(found_rows)

        result_rows.sort(key=lambda item: (
            str(item.get("gregorian_date") or ""), str(item.get("created_at") or ""),
            str(item.get("journal_no") or ""), str(item.get("line_no") or ""),
        ), reverse=True)

        journal_ids = sorted({str(item.get("journal_id") or "") for item in result_rows
                              if item.get("journal_id")})
        counterpart_map = {}
        for start in range(0, len(journal_ids), 350):
            batch = journal_ids[start:start + 350]
            placeholders = ",".join("?" for _ in batch)
            counterpart_rows = self.database.connection.execute(
                "SELECT l.journal_id,l.id AS journal_line_id,l.account_id, "
                "COALESCE(NULLIF(l.account_name_snapshot,''),a.account_name) AS account_name_snapshot, "
                "a.account_type,l.party_id,l.party_name_snapshot,l.description AS line_description, "
                "l.debit_minor,l.credit_minor "
                "FROM accounting_journal_lines l JOIN chart_of_accounts a ON a.id=l.account_id "
                "WHERE l.journal_id IN ({}) ORDER BY l.journal_id,l.line_no".format(placeholders), batch,
            ).fetchall()
            for counterpart_row in counterpart_rows:
                value = dict(counterpart_row)
                counterpart_map.setdefault(str(value.get("journal_id") or ""), []).append(value)
        for item in result_rows:
            current_line_id = str(item.get("journal_line_id") or "")
            item["counterpart_lines"] = tuple(
                dict(line) for line in counterpart_map.get(str(item.get("journal_id") or ""), ())
                if str(line.get("journal_line_id") or "") != current_line_id
            )
        return result_rows

    def get_account_balance(self, account_id, currency, start_date=None, end_date=None, party_id=None):
        if currency not in CURRENCIES:
            raise AccountingValidationError("واحد پول نامعتبر است.")
        clauses = ["l.account_id=?", "j.status='posted'", "j.currency_code=?"]
        params = [str(account_id), currency]
        if start_date:
            clauses.append("j.gregorian_date>=?")
            params.append(str(start_date))
        if end_date:
            clauses.append("j.gregorian_date<=?")
            params.append(str(end_date))
        if party_id:
            clauses.append("l.party_id=?")
            params.append(str(party_id))
        row = self.database.connection.execute(
            "SELECT COALESCE(SUM(l.debit_minor),0) AS debit_minor, "
            "COALESCE(SUM(l.credit_minor),0) AS credit_minor "
            "FROM accounting_journal_lines l JOIN accounting_journals j ON j.id=l.journal_id "
            "WHERE " + " AND ".join(clauses), params,
        ).fetchone()
        account = self.get_account(account_id)
        debit, credit = int(row["debit_minor"]), int(row["credit_minor"])
        normal_side = account["normal_side"] if account else "debit"
        normal_balance = (debit - credit) if normal_side == "debit" else (credit - debit)
        return {"debit_minor": debit, "credit_minor": credit,
                "net_debit_minor": debit - credit, "normal_side": normal_side,
                "normal_balance_minor": normal_balance, "currency_code": currency}

    @diagnostic_timed("accounting", "get_inventory_valuation_reconciliation_report", threshold_ms=150)
    def get_inventory_valuation_reconciliation_report(self, base_currency='IRT'):
        """Read-only three-way stock reconciliation: physical qty, valuation ledger, GL 1141."""
        inventory_service=getattr(self,'inventory_valuation_service',None)
        if inventory_service is None:
            raise AccountingValidationError('سرویس موجودی برای تطبیق دفتر ارزش در دسترس نیست.')
        report=inventory_service.get_inventory_valuation_reconciliation()
        gl=self.get_account_balance('system-account-1141',base_currency)
        valuation_value=int(report['totals']['valuation_value_minor'])
        gl_value=int(gl['net_debit_minor'])
        report['totals'].update({
            'account_1141_net_debit_minor':gl_value,
            'valuation_vs_1141_difference_minor':valuation_value-gl_value,
            'valuation_matches_account_1141':valuation_value==gl_value,
            'base_currency':base_currency,
        })
        return report

    def get_party_statement(self, party_id, currency, account_ids=None, start_date=None, end_date=None):
        if not party_id:
            raise AccountingValidationError("شخص برای دریافت گردش حساب مشخص نیست.")
        if currency not in CURRENCIES:
            raise AccountingValidationError("واحد پول نامعتبر است.")
        clauses = ["l.party_id=?", "j.status='posted'", "j.currency_code=?"]
        params = [str(party_id), currency]
        if account_ids:
            ids = [str(item) for item in account_ids]
            clauses.append("l.account_id IN ({})".format(",".join("?" for _ in ids)))
            params.extend(ids)
        if start_date:
            clauses.append("j.gregorian_date>=?")
            params.append(str(start_date))
        if end_date:
            clauses.append("j.gregorian_date<=?")
            params.append(str(end_date))
        rows = self.database.connection.execute(
            "SELECT j.journal_no,j.jalali_date,j.gregorian_date,j.description AS journal_description, "
            "j.source_module,j.source_type,j.source_id,j.source_document_no_snapshot, "
            "l.*,a.account_type,a.normal_side "
            "FROM accounting_journal_lines l JOIN accounting_journals j ON j.id=l.journal_id "
            "JOIN chart_of_accounts a ON a.id=l.account_id WHERE " + " AND ".join(clauses) +
            " ORDER BY j.gregorian_date,j.created_at,j.journal_no,l.line_no", params,
        ).fetchall()
        normalized_rows = []
        for row in rows:
            item = dict(row)
            item["account_code"] = item.get("account_code_snapshot") or item.get("account_code")
            item["account_name"] = item.get("account_name_snapshot") or item.get("account_name")
            normalized_rows.append(item)
        # Non-financial sample dispatches are memo-only statement entries.
        # They carry zero debit/credit, so they never alter party balances, while
        # both the receiving customer and the consignment owner can trace them.
        sample_service = getattr(self, "sample_dispatch_service", None)
        if sample_service is not None:
            try:
                for activity in sample_service.list_party_activities(
                        party_id, start_date=start_date, end_date=end_date):
                    normalized_rows.append({
                        "journal_no": activity.get("journal_no") or activity.get("document_no") or "",
                        "jalali_date": activity.get("jalali_date") or "",
                        "gregorian_date": activity.get("gregorian_date") or "",
                        "created_at": activity.get("created_at") or "",
                        "journal_description": activity.get("description") or "",
                        "description": activity.get("description") or "",
                        "source_module": "samples", "source_type": "sample_dispatch",
                        "source_id": activity.get("source_id") or activity.get("dispatch_id") or "",
                        "source_document_no_snapshot": activity.get("source_document_no_snapshot") or "",
                        "account_name": "اطلاع‌رسانی ارسال نمونه", "account_code": "",
                        "debit_minor": 0, "credit_minor": 0,
                        "currency_code": currency,
                    })
            except Exception:
                # A non-financial register must not make a financial statement unavailable.
                pass
        normalized_rows.sort(key=lambda item: (
            str(item.get("gregorian_date") or ""),
            str(item.get("created_at") or ""),
            str(item.get("journal_no") or ""),
        ))
        # One calculation path for all person roles.  In particular, a debit
        # immediately offsets an existing payable (supplier/owner), while a
        # credit immediately offsets a receivable (customer). Sample memo rows
        # have zero values and therefore do not affect the financial balance.
        result, _closing = calculate_party_running_balances(normalized_rows, 0)

        # A cheque can be entered into the separate cheque register before it is
        # attached to a cash receipt/payment voucher. Once attached, surface its
        # immutable number and bank snapshots directly on the party statement.
        transaction_ids = sorted({
            str(item.get("source_id") or "") for item in result
            if item.get("source_module") == "cashbank"
            and item.get("source_type") in ("cash_receipt", "cash_payment")
            and item.get("source_id")
        })
        if transaction_ids and self.database.connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='cash_transaction_components'").fetchone():
            cheque_map = {}
            for start in range(0, len(transaction_ids), 400):
                batch = transaction_ids[start:start + 400]
                placeholders = ",".join("?" for _ in batch)
                components = self.database.connection.execute(
                    "SELECT transaction_id,component_type,amount_minor,currency_code,"
                    "cheque_number_snapshot,bank_name_snapshot,sayadi_id_snapshot "
                    "FROM cash_transaction_components WHERE transaction_id IN ({}) "
                    "AND component_type IN ('cheque_received','cheque_issued','cheque_transfer') "
                    "ORDER BY created_at,id".format(placeholders), batch,
                ).fetchall()
                for component in components:
                    detail = dict(component)
                    cheque_map.setdefault(str(detail["transaction_id"]), []).append(detail)
            for item in result:
                details = cheque_map.get(str(item.get("source_id") or ""), ())
                item["cheque_details"] = tuple(details)
        return result

    def get_party_balances(self, party_id, currency):
        """Return posted balances grouped by control account for one party."""
        if not party_id:
            raise AccountingValidationError("شخص برای دریافت مانده تفصیلی مشخص نیست.")
        if currency not in CURRENCIES:
            raise AccountingValidationError("واحد پول نامعتبر است.")
        rows = self.database.connection.execute(
            "SELECT a.id AS account_id,a.account_code,a.account_name,a.account_type,a.normal_side,"
            "COALESCE(SUM(l.debit_minor),0) AS debit_minor,"
            "COALESCE(SUM(l.credit_minor),0) AS credit_minor "
            "FROM accounting_journal_lines l JOIN accounting_journals j ON j.id=l.journal_id "
            "JOIN chart_of_accounts a ON a.id=l.account_id "
            "WHERE l.party_id=? AND j.status='posted' AND j.currency_code=? "
            "GROUP BY a.id,a.account_code,a.account_name,a.account_type,a.normal_side "
            "ORDER BY a.account_code", (str(party_id), currency),
        ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            debit, credit = int(item["debit_minor"]), int(item["credit_minor"])
            item["net_debit_minor"] = debit - credit
            item["normal_balance_minor"] = (debit - credit) if item["normal_side"] == "debit" else (credit - debit)
            item["currency_code"] = currency
            result.append(item)
        return result

    @diagnostic_timed("accounting", "get_party_net_debit_balances", threshold_ms=100)
    def get_party_net_debit_balances(self, party_ids, currency):
        """Return net posted debit balances for many parties in grouped SQL queries.

        This is deliberately lighter than calling get_party_balances() once per
        party: the general party statement page only needs a single net value,
        not a per-control-account breakdown.
        """
        if currency not in CURRENCIES:
            raise AccountingValidationError("واحد پول نامعتبر است.")
        ids = list(dict.fromkeys(str(value) for value in (party_ids or ()) if str(value or "").strip()))
        result = {party_id: 0 for party_id in ids}
        # Stay under SQLite's bind-variable limit on older bundled SQLite builds.
        for offset in range(0, len(ids), 400):
            batch = ids[offset:offset + 400]
            placeholders = ",".join("?" for _ in batch)
            rows = self.database.connection.execute(
                "SELECT l.party_id, COALESCE(SUM(l.debit_minor),0)-COALESCE(SUM(l.credit_minor),0) AS net_debit_minor "
                "FROM accounting_journal_lines l JOIN accounting_journals j ON j.id=l.journal_id "
                "WHERE l.party_id IN ({}) AND j.status='posted' AND j.currency_code=? "
                "GROUP BY l.party_id".format(placeholders), tuple(batch) + (currency,),
            ).fetchall()
            for row in rows:
                result[str(row["party_id"])] = int(row["net_debit_minor"] or 0)
        return result

    def trial_balance(self, currency, start_date=None, end_date=None, include_zero=False):
        if currency not in CURRENCIES:
            raise AccountingValidationError("واحد پول نامعتبر است.")
        clauses = ["j.status='posted'", "j.currency_code=?"]
        params = [currency]
        if start_date:
            clauses.append("j.gregorian_date>=?")
            params.append(str(start_date))
        if end_date:
            clauses.append("j.gregorian_date<=?")
            params.append(str(end_date))
        rows = self.database.connection.execute(
            "SELECT a.id,a.account_code,a.account_name,a.account_type,a.normal_side, "
            "COALESCE(SUM(CASE WHEN j.id IS NOT NULL THEN l.debit_minor ELSE 0 END),0) debit_minor,"
            "COALESCE(SUM(CASE WHEN j.id IS NOT NULL THEN l.credit_minor ELSE 0 END),0) credit_minor "
            "FROM chart_of_accounts a LEFT JOIN accounting_journal_lines l ON l.account_id=a.id "
            "LEFT JOIN accounting_journals j ON j.id=l.journal_id AND " + " AND ".join(clauses) +
            " WHERE a.is_postable=1 GROUP BY a.id,a.account_code,a.account_name,a.account_type,a.normal_side "
            "ORDER BY a.account_code", params,
        ).fetchall()
        result = []
        for row in rows:
            debit, credit = int(row["debit_minor"]), int(row["credit_minor"])
            if include_zero or debit or credit:
                item = dict(row)
                item["balance_minor"] = (debit - credit) if row["normal_side"] == "debit" else (credit - debit)
                item["currency_code"] = currency
                result.append(item)
        return result

    def _audit(self, conn, journal_id, account_id, actor_user_id, event_type, details):
        conn.execute("""INSERT INTO accounting_audit(
            id,journal_id,account_id,occurred_at,actor_user_id,event_type,details_json)
            VALUES(?,?,?,?,?,?,?)""",
            (_new_id(), str(journal_id or ""), str(account_id or ""), _now_text(),
             str(actor_user_id or "system"), str(event_type), _json(details)))
