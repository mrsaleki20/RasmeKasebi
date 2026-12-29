"""Independent cheque register and lifecycle service (Stage 24.1).

The registry intentionally does not post to cash, bank balances or the general
ledger. A cheque is not cash until an explicit later collection/payment workflow
records the real settlement in the accounting ledger.
"""
import os
import sqlite3
from decimal import Decimal, InvalidOperation
import uuid
import json
import unicodedata
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone

from rasme_shared_core.persian_text import to_standard_digits, search_matches
from .fiscal_lock import guard_document, guard_payload


DIRECTIONS = ("received", "issued")
STATUSES = {
    "received": ("received", "in_clearing", "collected", "collected_cash", "returned", "returned_delivered", "transferred", "cancelled"),
    "issued": ("issued", "paid", "returned", "cancelled"),
}
INITIAL_STATUS = {"received": "received", "issued": "issued"}
TRANSITIONS = {
    "received": {
        # Collection, bank clearing and return are only recorded through the
        # dedicated journal-aware operations below. Generic status changes
        # must not affect cash/bank balances or bypass the audit trail.
        "received": ("transferred", "cancelled"),
        "in_clearing": ("cancelled",),
        "returned": ("cancelled",),
        "transferred": ("received", "cancelled"),
        "collected": (),
        "collected_cash": (),
        "cancelled": (),
    },
    "issued": {
        # Passing an issued cheque is a bank-accounting operation and is
        # intentionally excluded from generic status changes.
        "issued": ("cancelled",),
        "returned": ("cancelled",),
        "paid": (),
        "cancelled": (),
    },
}
STATUS_TITLES = {
    "received": "دریافت‌شده",
    "in_clearing": "در جریان وصول",
    "collected": "وصول‌شده به حساب بانکی",
    "collected_cash": "وصول نقدی‌شده",
    "returned": "برگشتی",
    "returned_delivered": "عودت داده‌شده به صادرکننده",
    "issued": "صادرشده",
    "paid": "پاس‌شده",
    "cancelled": "باطل‌شده",
    "transferred": "منتقل‌شده به شخص دیگر",
}
DIRECTION_TITLES = {"received": "چک دریافتی", "issued": "چک پرداختی"}


_SYSTEM_CHEQUE_ROLLBACK_REASONS = (
    "ثبت مجموعه چک‌ها و سند مالی کامل نشد.",
    "اعتبارسنجی عملیات مالی پیش از ثبت نهایی شکست خورد.",
    "ثبت سند دریافت/پرداخت مرتبط انجام نشد.",
    "اتصال چک به سند مالی کامل نشد؛ سند مالی برگشت داده شد.",
)



def _create_integrity_error_message(exc):
    """Translate only the exact cheque identity constraints as duplicates."""
    message = str(exc or "")
    if "cheques.sayadi_id" in message:
        return "شناسهٔ صیادی این چک قبلاً در دفتر ثبت شده است."
    if "cheques.id" in message:
        return "شناسهٔ داخلی چک تکراری است؛ ثبت مجدداً انجام نشد."
    if "UNIQUE" in message.upper():
        return "ثبت چک به‌دلیل برخورد با قید یکتایی دیگری انجام نشد: {}".format(message[:220])
    return "اطلاعات چک با محدودیت‌های دفتر چک سازگار نیست: {}".format(message[:180])

def _identity_text(value):
    """Normalize Persian/Arabic text for cheque identity comparisons only."""
    value = unicodedata.normalize("NFKC", str(value or ""))
    value = value.replace("ي", "ی").replace("ى", "ی").replace("ك", "ک")
    return " ".join(value.split()).casefold()


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _id():
    return str(uuid.uuid4())


def _iso_date(value, field_title):
    raw = str(value or "").strip()
    try:
        parsed = date.fromisoformat(raw)
    except (TypeError, ValueError):
        raise ChequeValidationError("{} معتبر نیست.".format(field_title))
    return parsed.isoformat()


class ChequeValidationError(ValueError):
    """Raised when a cheque record or status transition is invalid."""


class ChequeDatabase:
    SCHEMA_VERSION = 9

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
            if current > self.SCHEMA_VERSION:
                raise RuntimeError("ساختار دفتر چک از نسخه برنامه جدیدتر است.")
            conn.execute("""CREATE TABLE IF NOT EXISTS cheques(
                id TEXT PRIMARY KEY,
                direction TEXT NOT NULL CHECK(direction IN ('received','issued')),
                cheque_number TEXT NOT NULL,
                bank_name TEXT NOT NULL,
                branch_name TEXT NOT NULL DEFAULT '',
                party_id TEXT NOT NULL DEFAULT '',
                party_name_snapshot TEXT NOT NULL,
                financial_account_id TEXT NOT NULL DEFAULT '',
                amount_minor INTEGER NOT NULL CHECK(amount_minor > 0),
                currency_code TEXT NOT NULL CHECK(currency_code IN ('IRR','IRT')),
                issue_date TEXT NOT NULL,
                due_date TEXT NOT NULL,
                status TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                sayadi_id TEXT NOT NULL DEFAULT '',
                current_holder_party_id TEXT NOT NULL DEFAULT '',
                current_holder_name_snapshot TEXT NOT NULL DEFAULT 'فروشگاه',
                created_at TEXT NOT NULL,
                created_by_user_id TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                updated_by_user_id TEXT NOT NULL,
                CHECK(due_date >= issue_date)
            )""")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_cheques_due ON cheques(direction,status,due_date)")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_cheques_register_order ON cheques(due_date,created_at DESC,id)")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_cheques_status_counts ON cheques(direction,status)")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_cheques_party ON cheques(party_id,direction,created_at)")
            conn.execute("""CREATE TABLE IF NOT EXISTS cheque_status_events(
                id TEXT PRIMARY KEY,
                cheque_id TEXT NOT NULL,
                from_status TEXT NOT NULL DEFAULT '',
                to_status TEXT NOT NULL,
                event_at TEXT NOT NULL,
                actor_user_id TEXT NOT NULL,
                note TEXT NOT NULL DEFAULT '',
                FOREIGN KEY(cheque_id) REFERENCES cheques(id) ON DELETE RESTRICT
            )""")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_cheque_events_cheque ON cheque_status_events(cheque_id,event_at)")
            if current < 2:
                columns = {row[1] for row in conn.execute("PRAGMA table_info(cheques)").fetchall()}
                if "sayadi_id" not in columns:
                    conn.execute("ALTER TABLE cheques ADD COLUMN sayadi_id TEXT NOT NULL DEFAULT ''")
                if "current_holder_party_id" not in columns:
                    conn.execute("ALTER TABLE cheques ADD COLUMN current_holder_party_id TEXT NOT NULL DEFAULT ''")
                if "current_holder_name_snapshot" not in columns:
                    conn.execute("ALTER TABLE cheques ADD COLUMN current_holder_name_snapshot TEXT NOT NULL DEFAULT 'فروشگاه'")
                conn.execute("""CREATE TABLE IF NOT EXISTS cheque_holder_events(
                    id TEXT PRIMARY KEY, cheque_id TEXT NOT NULL,
                    from_holder_party_id TEXT NOT NULL DEFAULT '',
                    from_holder_name_snapshot TEXT NOT NULL DEFAULT 'فروشگاه',
                    to_holder_party_id TEXT NOT NULL DEFAULT '',
                    to_holder_name_snapshot TEXT NOT NULL DEFAULT 'فروشگاه',
                    event_at TEXT NOT NULL, actor_user_id TEXT NOT NULL,
                    cash_transaction_id TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
                    FOREIGN KEY(cheque_id) REFERENCES cheques(id) ON DELETE RESTRICT
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_cheque_holder_events_cheque ON cheque_holder_events(cheque_id,event_at)")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_cheques_sayadi ON cheques(sayadi_id) WHERE sayadi_id <> ''")
                conn.execute("PRAGMA user_version=2")
                current = 2
            if current < 3:
                conn.execute("""CREATE TABLE IF NOT EXISTS cheque_financial_events(
                    id TEXT PRIMARY KEY,
                    cheque_id TEXT NOT NULL,
                    cash_transaction_id TEXT NOT NULL,
                    component_type TEXT NOT NULL CHECK(component_type IN (
                        'cheque_received','cheque_issued','cheque_transfer','cheque_return')),
                    event_at TEXT NOT NULL,
                    actor_user_id TEXT NOT NULL,
                    note TEXT NOT NULL DEFAULT '',
                    FOREIGN KEY(cheque_id) REFERENCES cheques(id) ON DELETE RESTRICT
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_cheque_financial_events_cheque ON cheque_financial_events(cheque_id,event_at)")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_cheque_financial_events_transaction ON cheque_financial_events(cash_transaction_id)")
                conn.execute("""CREATE UNIQUE INDEX IF NOT EXISTS ux_cheque_initial_financial_link
                    ON cheque_financial_events(cheque_id,component_type)
                    WHERE component_type IN ('cheque_received','cheque_issued')""")
                conn.execute("PRAGMA user_version=3")
                current = 3
            if current < 4:
                conn.execute("""CREATE TABLE IF NOT EXISTS cheque_deposits(
                    id TEXT PRIMARY KEY,
                    cheque_id TEXT NOT NULL,
                    bank_account_id TEXT NOT NULL,
                    amount_minor INTEGER NOT NULL CHECK(amount_minor > 0),
                    currency_code TEXT NOT NULL CHECK(currency_code IN ('IRR','IRT')),
                    status TEXT NOT NULL CHECK(status IN ('in_clearing','collected','returned')),
                    deposit_date TEXT NOT NULL,
                    deposited_at TEXT NOT NULL,
                    deposited_by_user_id TEXT NOT NULL,
                    confirmed_date TEXT NOT NULL DEFAULT '',
                    confirmed_at TEXT NOT NULL DEFAULT '',
                    confirmed_by_user_id TEXT NOT NULL DEFAULT '',
                    accounting_journal_id TEXT NOT NULL DEFAULT '',
                    note TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY(cheque_id) REFERENCES cheques(id) ON DELETE RESTRICT
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_cheque_deposits_cheque ON cheque_deposits(cheque_id,created_at)")
                conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_cheque_one_active_deposit ON cheque_deposits(cheque_id) WHERE status='in_clearing'")
                conn.execute("""CREATE TABLE IF NOT EXISTS cheque_settlement_events(
                    id TEXT PRIMARY KEY,
                    cheque_id TEXT NOT NULL,
                    settlement_type TEXT NOT NULL CHECK(settlement_type IN ('cash','bank')),
                    financial_account_id TEXT NOT NULL,
                    amount_minor INTEGER NOT NULL CHECK(amount_minor > 0),
                    currency_code TEXT NOT NULL CHECK(currency_code IN ('IRR','IRT')),
                    settlement_date TEXT NOT NULL,
                    settled_at TEXT NOT NULL,
                    actor_user_id TEXT NOT NULL,
                    accounting_journal_id TEXT NOT NULL UNIQUE,
                    deposit_id TEXT NOT NULL DEFAULT '',
                    note TEXT NOT NULL DEFAULT '',
                    FOREIGN KEY(cheque_id) REFERENCES cheques(id) ON DELETE RESTRICT
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_cheque_settlements_cheque ON cheque_settlement_events(cheque_id,settled_at)")
                conn.execute("""CREATE TABLE IF NOT EXISTS cheque_edit_events(
                    id TEXT PRIMARY KEY,
                    cheque_id TEXT NOT NULL,
                    edited_at TEXT NOT NULL,
                    actor_user_id TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    before_json TEXT NOT NULL,
                    after_json TEXT NOT NULL,
                    FOREIGN KEY(cheque_id) REFERENCES cheques(id) ON DELETE RESTRICT
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_cheque_edits_cheque ON cheque_edit_events(cheque_id,edited_at)")
                conn.execute("PRAGMA user_version=4")
                current = 4
            if current < 5:
                conn.execute("""CREATE TABLE IF NOT EXISTS cheque_return_events(
                    id TEXT PRIMARY KEY,
                    cheque_id TEXT NOT NULL,
                    return_date TEXT NOT NULL,
                    returned_at TEXT NOT NULL,
                    actor_user_id TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    accounting_journal_id TEXT NOT NULL DEFAULT '',
                    FOREIGN KEY(cheque_id) REFERENCES cheques(id) ON DELETE RESTRICT
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_cheque_returns_cheque ON cheque_return_events(cheque_id,returned_at)")
                conn.execute("PRAGMA user_version=5")
                current = 5
            if current < 6:
                # Per-user, idempotent in-app cheque reminders and status-change
                # notifications. This ledger is deliberately separate from
                # accounting journals: creating or reading an alert has no
                # effect on cash, bank, receivables, payables, or the general ledger.
                conn.execute("""CREATE TABLE IF NOT EXISTS cheque_alert_notifications(
                    id TEXT PRIMARY KEY,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    user_id TEXT NOT NULL,
                    cheque_id TEXT NOT NULL,
                    category TEXT NOT NULL,
                    notification_kind TEXT NOT NULL CHECK(notification_kind IN ('follow_up','status_event')),
                    trigger_date TEXT NOT NULL,
                    due_date TEXT NOT NULL DEFAULT '',
                    source_event_id TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL,
                    generated_at TEXT NOT NULL,
                    delivery_channel TEXT NOT NULL DEFAULT 'in_app',
                    delivery_status TEXT NOT NULL DEFAULT 'available'
                        CHECK(delivery_status IN ('available','pending','sent','failed','not_configured')),
                    sent_at TEXT NOT NULL DEFAULT '',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT NOT NULL DEFAULT '',
                    read_at TEXT NOT NULL DEFAULT '',
                    FOREIGN KEY(cheque_id) REFERENCES cheques(id) ON DELETE RESTRICT
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_cheque_alert_user_time ON cheque_alert_notifications(user_id,generated_at)")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_cheque_alert_cheque ON cheque_alert_notifications(cheque_id,generated_at)")
                conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_cheque_alert_source_event_user ON cheque_alert_notifications(user_id,source_event_id) WHERE source_event_id <> ''")
                conn.execute("PRAGMA user_version=6")
            if current < 7:
                # A cleared issued cheque is different from an incoming cheque
                # collection. Store the pass date and bank reference separately,
                # with the related bank journal, so the bank debit and cheque-
                # payable settlement remain auditable and cannot be duplicated.
                conn.execute("""CREATE TABLE IF NOT EXISTS cheque_issued_pass_events(
                    id TEXT PRIMARY KEY,
                    cheque_id TEXT NOT NULL UNIQUE,
                    financial_account_id TEXT NOT NULL,
                    amount_minor INTEGER NOT NULL CHECK(amount_minor > 0),
                    currency_code TEXT NOT NULL CHECK(currency_code IN ('IRR','IRT')),
                    pass_date TEXT NOT NULL,
                    passed_at TEXT NOT NULL,
                    actor_user_id TEXT NOT NULL,
                    bank_reference TEXT NOT NULL DEFAULT '',
                    accounting_journal_id TEXT NOT NULL UNIQUE,
                    note TEXT NOT NULL DEFAULT '',
                    FOREIGN KEY(cheque_id) REFERENCES cheques(id) ON DELETE RESTRICT
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_cheque_issued_pass_date ON cheque_issued_pass_events(pass_date,passed_at)")
                conn.execute("PRAGMA user_version=7")
                current = 7
            if current < 8:
                # A bounced incoming cheque may later be physically handed back
                # to its original issuer. Keep that handover separate from the
                # bank-return event and retain the printable receipt reference.
                conn.execute("""CREATE TABLE IF NOT EXISTS cheque_return_delivery_events(
                    id TEXT PRIMARY KEY,
                    cheque_id TEXT NOT NULL UNIQUE,
                    receipt_no TEXT NOT NULL UNIQUE,
                    handover_date TEXT NOT NULL,
                    handed_over_at TEXT NOT NULL,
                    actor_user_id TEXT NOT NULL,
                    recipient_party_id TEXT NOT NULL,
                    recipient_name_snapshot TEXT NOT NULL,
                    note TEXT NOT NULL DEFAULT '',
                    FOREIGN KEY(cheque_id) REFERENCES cheques(id) ON DELETE RESTRICT
                )""")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_cheque_return_delivery_date ON cheque_return_delivery_events(handover_date,handed_over_at)")
                conn.execute("PRAGMA user_version=8")
            # Activity lookups are filtered by bank account and event date.
            # These additive indexes are safe for existing databases and avoid
            # repeated full-table scans when users open the bank follow-up page.
            conn.execute("CREATE INDEX IF NOT EXISTS ix_cheques_bank_activity_account_date ON cheques(financial_account_id,direction,issue_date)")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_cheque_deposits_bank_activity_date ON cheque_deposits(bank_account_id,deposit_date)")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_cheque_settlements_account_date ON cheque_settlement_events(financial_account_id,settlement_date)")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_cheque_issued_pass_account_date ON cheque_issued_pass_events(financial_account_id,pass_date)")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_cheque_returns_return_date ON cheque_return_events(return_date,cheque_id)")
        # The old table-level UNIQUE(direction, bank_name, cheque_number) was
        # too broad: cheque serials can repeat for different issuers/issue dates.
        # Rebuild only the parent table with foreign keys disabled outside a
        # transaction, then verify every child reference before committing.
        self._migrate_cheque_identity_v9()

    def _migrate_cheque_identity_v9(self):
        current = int(self.connection.execute("PRAGMA user_version").fetchone()[0])
        if current >= 9:
            self.connection.execute(
                "CREATE INDEX IF NOT EXISTS ix_cheques_identity_lookup "
                "ON cheques(direction,cheque_number,issue_date,party_id)"
            )
            return
        self.connection.execute("PRAGMA foreign_keys=OFF")
        try:
            self.connection.execute("BEGIN IMMEDIATE")
            columns = (
                "id,direction,cheque_number,bank_name,branch_name,party_id,party_name_snapshot,"
                "financial_account_id,amount_minor,currency_code,issue_date,due_date,status,"
                "description,sayadi_id,current_holder_party_id,current_holder_name_snapshot,"
                "created_at,created_by_user_id,updated_at,updated_by_user_id"
            )
            self.connection.execute("""CREATE TABLE cheques_v9(
                id TEXT PRIMARY KEY,
                direction TEXT NOT NULL CHECK(direction IN ('received','issued')),
                cheque_number TEXT NOT NULL,
                bank_name TEXT NOT NULL,
                branch_name TEXT NOT NULL DEFAULT '',
                party_id TEXT NOT NULL DEFAULT '',
                party_name_snapshot TEXT NOT NULL,
                financial_account_id TEXT NOT NULL DEFAULT '',
                amount_minor INTEGER NOT NULL CHECK(amount_minor > 0),
                currency_code TEXT NOT NULL CHECK(currency_code IN ('IRR','IRT')),
                issue_date TEXT NOT NULL,
                due_date TEXT NOT NULL,
                status TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                sayadi_id TEXT NOT NULL DEFAULT '',
                current_holder_party_id TEXT NOT NULL DEFAULT '',
                current_holder_name_snapshot TEXT NOT NULL DEFAULT 'فروشگاه',
                created_at TEXT NOT NULL,
                created_by_user_id TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                updated_by_user_id TEXT NOT NULL,
                CHECK(due_date >= issue_date)
            )""")
            self.connection.execute(
                "INSERT INTO cheques_v9({}) SELECT {} FROM cheques".format(columns, columns)
            )
            self.connection.execute("DROP TABLE cheques")
            self.connection.execute("ALTER TABLE cheques_v9 RENAME TO cheques")
            for statement in (
                "CREATE INDEX IF NOT EXISTS ix_cheques_due ON cheques(direction,status,due_date)",
                "CREATE INDEX IF NOT EXISTS ix_cheques_register_order ON cheques(due_date,created_at DESC,id)",
                "CREATE INDEX IF NOT EXISTS ix_cheques_status_counts ON cheques(direction,status)",
                "CREATE INDEX IF NOT EXISTS ix_cheques_party ON cheques(party_id,direction,created_at)",
                "CREATE INDEX IF NOT EXISTS ix_cheques_sayadi ON cheques(sayadi_id) WHERE sayadi_id <> ''",
                "CREATE INDEX IF NOT EXISTS ix_cheques_bank_activity_account_date ON cheques(financial_account_id,direction,issue_date)",
                "CREATE INDEX IF NOT EXISTS ix_cheques_identity_lookup ON cheques(direction,cheque_number,issue_date,party_id)",
                "CREATE INDEX IF NOT EXISTS ix_cheques_identity_date ON cheques(direction,issue_date)",
            ):
                self.connection.execute(statement)
            violations = self.connection.execute("PRAGMA foreign_key_check").fetchall()
            if violations:
                raise RuntimeError(
                    "مهاجرت شناسهٔ چک‌ها متوقف شد؛ ارجاع‌های وابسته ناسازگار هستند: {}".format(len(violations))
                )
            self.connection.execute("PRAGMA user_version=9")
            self.connection.commit()
        except Exception:
            if self.connection.in_transaction:
                self.connection.rollback()
            raise
        finally:
            self.connection.execute("PRAGMA foreign_keys=ON")

    def close(self):
        """Close the independent cheque registry connection."""
        self.connection.close()


class ChequeService:
    """Register, query and transition received/issued cheques with audit history."""

    def __init__(self, database):
        self.database = database

    @staticmethod
    def _normalize_payload(payload):
        data = dict(payload or {})
        direction = str(data.get("direction") or "").strip()
        if direction not in DIRECTIONS:
            raise ChequeValidationError("نوع چک باید دریافتی یا پرداختی باشد.")
        number = "".join(to_standard_digits(str(data.get("cheque_number") or "").strip()).split())
        bank = str(data.get("bank_name") or "").strip()
        sayadi_id = to_standard_digits(str(data.get("sayadi_id") or "").strip()).replace(" ", "")
        if sayadi_id and (not sayadi_id.isdigit() or len(sayadi_id) != 16):
            raise ChequeValidationError('شناسه صیادی در صورت وارد شدن باید دقیقاً ۱۶ رقم باشد.')
        party_name = str(data.get("party_name") or data.get("party_name_snapshot") or "").strip()
        if not number or len(number) > 80:
            raise ChequeValidationError("شماره چک را به‌درستی وارد کنید.")
        if not bank or len(bank) > 100:
            raise ChequeValidationError("نام بانک الزامی است.")
        if not party_name or len(party_name) > 160:
            raise ChequeValidationError("نام طرف حساب الزامی است.")
        amount = data.get("amount_minor")
        if isinstance(amount, bool):
            raise ChequeValidationError("مبلغ چک معتبر نیست.")
        try:
            parsed_amount = Decimal(str(amount))
            if not parsed_amount.is_finite() or parsed_amount != parsed_amount.to_integral_value():
                raise ValueError
            amount = int(parsed_amount)
        except (TypeError, ValueError, InvalidOperation):
            raise ChequeValidationError("مبلغ چک باید عدد صحیح باشد.")
        if amount <= 0:
            raise ChequeValidationError("مبلغ چک باید بیشتر از صفر باشد.")
        currency = str(data.get("currency_code") or "IRT").upper()
        if currency not in ("IRR", "IRT"):
            raise ChequeValidationError("واحد پول چک معتبر نیست.")
        issue_date = _iso_date(data.get("issue_date"), "تاریخ صدور")
        due_date = _iso_date(data.get("due_date"), "تاریخ سررسید")
        if due_date < issue_date:
            raise ChequeValidationError("تاریخ سررسید نمی‌تواند پیش از تاریخ صدور باشد.")
        return {
            "direction": direction,
            "cheque_number": number,
            "bank_name": bank,
            "sayadi_id": sayadi_id,
            "branch_name": str(data.get("branch_name") or "").strip()[:100],
            "party_id": str(data.get("party_id") or "").strip(),
            "party_name_snapshot": party_name,
            "financial_account_id": str(data.get("financial_account_id") or "").strip(),
            "amount_minor": amount,
            "currency_code": currency,
            "issue_date": issue_date,
            "due_date": due_date,
            "description": str(data.get("description") or "").strip(),
        }

    @staticmethod
    def _same_party_identity(existing, data):
        existing_id = str(existing.get("party_id") or "").strip()
        new_id = str(data.get("party_id") or "").strip()
        if existing_id and new_id:
            return existing_id == new_id
        return _identity_text(existing.get("party_name_snapshot")) == _identity_text(data.get("party_name_snapshot"))

    @classmethod
    def _same_cheque_identity(cls, existing, data):
        existing_sayadi = str(existing.get("sayadi_id") or "").strip()
        new_sayadi = str(data.get("sayadi_id") or "").strip()
        # If both records carry a Sayadi identifier, it is the strongest key.
        # If only one side has it (legacy cheque entered before Sayadi was known),
        # fall back to the paper-cheque identity so a second copy is not created.
        if existing_sayadi and new_sayadi:
            return existing_sayadi == new_sayadi
        existing_number = "".join(to_standard_digits(str(existing.get("cheque_number") or "")).split())
        return (
            str(existing.get("direction") or "") == str(data.get("direction") or "")
            and existing_number == data.get("cheque_number")
            and _identity_text(existing.get("bank_name")) == _identity_text(data.get("bank_name"))
            and _identity_text(existing.get("branch_name")) == _identity_text(data.get("branch_name"))
            and str(existing.get("issue_date") or "") == str(data.get("issue_date") or "")
            and cls._same_party_identity(existing, data)
        )

    @classmethod
    def _same_cheque_details(cls, existing, data):
        existing_sayadi = str(existing.get("sayadi_id") or "").strip()
        new_sayadi = str(data.get("sayadi_id") or "").strip()
        sayadi_compatible = not (existing_sayadi and new_sayadi) or existing_sayadi == new_sayadi
        return cls._same_cheque_identity(existing, data) and sayadi_compatible and all((
            int(existing.get("amount_minor") or 0) == int(data.get("amount_minor") or 0),
            str(existing.get("currency_code") or "").upper() == str(data.get("currency_code") or "").upper(),
            str(existing.get("due_date") or "") == str(data.get("due_date") or ""),
            str(existing.get("financial_account_id") or "") == str(data.get("financial_account_id") or ""),
        ))

    def _find_existing_identity(self, conn, data):
        sayadi_id = str(data.get("sayadi_id") or "").strip()
        if sayadi_id:
            rows = conn.execute(
                "SELECT * FROM cheques WHERE sayadi_id=? ORDER BY created_at,id",
                (sayadi_id,),
            ).fetchall()
            if rows:
                if len(rows) > 1:
                    raise ChequeValidationError(
                        "این شناسهٔ صیادی در دفتر چک بیش از یک بار دیده می‌شود؛ ابتدا سوابق چک را بررسی کنید."
                    )
                return dict(rows[0])
        # Serial numbers are not globally unique across every cheque issuer.
        # Match the issuer/party, branch and issue date as well as bank and
        # direction. This keeps true duplicates blocked without rejecting a
        # different customer's cheque that happens to have the same serial.
        rows = conn.execute(
            "SELECT * FROM cheques WHERE direction=? AND issue_date=?",
            (data["direction"], data["issue_date"]),
        ).fetchall()
        for row in rows:
            candidate = dict(row)
            stored_number = "".join(to_standard_digits(str(candidate.get("cheque_number") or "")).split())
            if stored_number == data["cheque_number"] and self._same_cheque_identity(candidate, data):
                return candidate
        return None

    def _has_cheque_activity(self, conn, cheque_id):
        # Any downstream financial/lifecycle activity makes automatic reuse
        # unsafe. A genuinely saved cheque must be selected from the existing
        # cheque list instead of being silently re-created.
        tables = (
            "cheque_financial_events", "cheque_deposits", "cheque_settlement_events",
            "cheque_holder_events", "cheque_edit_events", "cheque_return_events",
            "cheque_issued_pass_events", "cheque_return_delivery_events",
            "cheque_alert_notifications",
        )
        for table in tables:
            if table == "cheque_edit_events":
                # A single edit generated by restoring a system-rolled-back
                # provisional cheque is still an unposted registration. It must
                # remain eligible for rollback if the next finance validation
                # also fails. Any user/business edit still blocks auto-cancellation.
                row = conn.execute(
                    "SELECT 1 FROM cheque_edit_events WHERE cheque_id=? "
                    "AND reason<>? LIMIT 1",
                    (str(cheque_id), "بازیابی رکورد موقت پس از اصلاح اطلاعات عملیات مالی ناموفق"),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT 1 FROM {} WHERE cheque_id=? LIMIT 1".format(table), (str(cheque_id),)
                ).fetchone()
            if row:
                return True
        return False

    def _is_retryable_unlinked_record(self, conn, record):
        if self._has_cheque_activity(conn, record["id"]):
            return False
        initial = INITIAL_STATUS.get(str(record.get("direction") or ""))
        if record.get("status") not in (initial, "cancelled"):
            return False
        events = conn.execute(
            "SELECT from_status,to_status,note FROM cheque_status_events WHERE cheque_id=? ORDER BY event_at,id",
            (str(record["id"]),),
        ).fetchall()
        if not events:
            return False
        for index, event in enumerate(events):
            from_status = str(event["from_status"] or "")
            to_status = str(event["to_status"] or "")
            note = str(event["note"] or "")
            if index == 0 and from_status == "" and to_status == initial and note == "ثبت اولیه چک":
                continue
            if (from_status == initial and to_status == "cancelled"
                    and any(note == reason or note.startswith("لغو خودکار ثبت چک به‌دلیل شکست عملیات مالی:")
                            for reason in _SYSTEM_CHEQUE_ROLLBACK_REASONS)):
                continue
            if (from_status == "cancelled" and to_status == initial
                    and note.startswith("بازیابی ثبت چک پس از تلاش ناموفق ثبت سند مالی")):
                continue
            return False
        return True

    @guard_payload(ChequeValidationError, date_key="issue_date")
    def create(self, actor_user_id, payload):
        data = self._normalize_payload(payload)
        now = _now()
        cheque_id = _id()
        status = INITIAL_STATUS[data["direction"]]
        try:
            with self.database.transaction() as conn:
                existing = self._find_existing_identity(conn, data)
                if existing:
                    retryable = self._is_retryable_unlinked_record(conn, existing)
                    same_details = self._same_cheque_details(existing, data)
                    if retryable and (same_details or str(existing.get("status") or "") == "cancelled"):
                        # A cheque cancelled by a failed financial-form attempt is a
                        # provisional orphan, not a completed cheque lifecycle item.
                        # It may be safely refreshed from the corrected retry because
                        # no financial or holder event exists and its full history is
                        # limited to the initial registration/system rollback.
                        before = dict(existing)
                        changes = not same_details
                        if changes:
                            conn.execute("""UPDATE cheques SET amount_minor=?,currency_code=?,due_date=?,
                                financial_account_id=?,description=?,sayadi_id=CASE WHEN ?<>'' THEN ? ELSE sayadi_id END,
                                updated_at=?,updated_by_user_id=? WHERE id=?""", (
                                data["amount_minor"], data["currency_code"], data["due_date"],
                                data["financial_account_id"], data["description"], data.get("sayadi_id") or "",
                                data.get("sayadi_id") or "", now, str(actor_user_id or ""), str(existing["id"]),
                            ))
                            after = dict(conn.execute(
                                "SELECT * FROM cheques WHERE id=?", (str(existing["id"]),)
                            ).fetchone())
                            conn.execute("""INSERT INTO cheque_edit_events(
                                id,cheque_id,edited_at,actor_user_id,reason,before_json,after_json
                            ) VALUES(?,?,?,?,?,?,?)""", (
                                _id(), str(existing["id"]), now, str(actor_user_id or ""),
                                "بازیابی رکورد موقت پس از اصلاح اطلاعات عملیات مالی ناموفق",
                                json.dumps(before, ensure_ascii=False, sort_keys=True, default=str),
                                json.dumps(after, ensure_ascii=False, sort_keys=True, default=str),
                            ))
                        if str(existing.get("status") or "") == "cancelled":
                            conn.execute(
                                "UPDATE cheques SET status=?,current_holder_party_id='',"
                                "current_holder_name_snapshot=?,updated_at=?,updated_by_user_id=? WHERE id=?",
                                (status, "فروشگاه" if data["direction"] == "received" else data["party_name_snapshot"],
                                 now, str(actor_user_id or ""), str(existing["id"])),
                            )
                            conn.execute("""INSERT INTO cheque_status_events(
                                id,cheque_id,from_status,to_status,event_at,actor_user_id,note
                            ) VALUES(?,?,?,?,?,?,?)""", (
                                _id(), str(existing["id"]), "cancelled", status, now,
                                str(actor_user_id or ""),
                                "بازیابی ثبت چک پس از تلاش ناموفق ثبت سند مالی؛ بدون ایجاد چک تکراری",
                            ))
                        existing = dict(conn.execute(
                            "SELECT * FROM cheques WHERE id=?", (str(existing["id"]),)
                        ).fetchone())
                        # Exact retries are idempotent; corrected retries only
                        # refresh a system-rolled-back orphan and are audit-logged.
                        return existing
                    detail_suffix = (
                        "این رکورد قبلاً ثبت شده ولی به سند مالی متصل نشده است؛ از تب «چک ثبت‌شده» آن را انتخاب کنید."
                        if retryable else
                        "این چک سابقهٔ مالی یا عملیاتی دارد و نباید دوباره ثبت شود؛ از فهرست چک‌های ثبت‌شده آن را انتخاب کنید."
                    )
                    raise ChequeValidationError(
                        "چکی با همین مشخصات هویتی در دفتر چک پیدا شد: شماره {}، بانک {}، شعبه {}، صادرکننده {}، "
                        "تاریخ صدور {}، مبلغ ثبت‌شده {}، سررسید {} و وضعیت {}. {}".format(
                            existing.get("cheque_number") or "—", existing.get("bank_name") or "—",
                            existing.get("branch_name") or "—", existing.get("party_name_snapshot") or "—",
                            existing.get("issue_date") or "—", existing.get("amount_minor") or "—",
                            existing.get("due_date") or "—",
                            STATUS_TITLES.get(str(existing.get("status") or ""), existing.get("status") or "—"),
                            detail_suffix,
                        )
                    )
                conn.execute("""INSERT INTO cheques(
                    id,direction,cheque_number,bank_name,branch_name,party_id,party_name_snapshot,
                    financial_account_id,amount_minor,currency_code,issue_date,due_date,status,
                    description,sayadi_id,current_holder_party_id,current_holder_name_snapshot,
                    created_at,created_by_user_id,updated_at,updated_by_user_id
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
                    cheque_id, data["direction"], data["cheque_number"], data["bank_name"],
                    data["branch_name"], data["party_id"], data["party_name_snapshot"],
                    data["financial_account_id"], data["amount_minor"], data["currency_code"],
                    data["issue_date"], data["due_date"], status, data["description"], data["sayadi_id"],
                    "" if data["direction"] == "received" else data["party_id"],
                    "فروشگاه" if data["direction"] == "received" else data["party_name_snapshot"],
                    now, str(actor_user_id or ""), now, str(actor_user_id or ""),
                ))
                conn.execute("""INSERT INTO cheque_status_events(
                    id,cheque_id,from_status,to_status,event_at,actor_user_id,note
                ) VALUES(?,?,?,?,?,?,?)""", (
                    _id(), cheque_id, "", status, now, str(actor_user_id or ""), "ثبت اولیه چک",
                ))
        except sqlite3.IntegrityError as exc:
            # An unrelated unique key must never be reported as a duplicate cheque.
            raise ChequeValidationError(_create_integrity_error_message(exc))
        return self.get(cheque_id)

    def cancel_unlinked_registration(self, actor_user_id, cheque_id, note=""):
        """Audit-cancel a cheque created for a financial form that did not post.

        This is an administrative rollback, not a real cheque lifecycle operation,
        so future due dates must not prevent it. It is allowed only while the cheque
        is still in its initial state and has no financial or holder events.
        """
        now = _now()
        with self.database.transaction() as conn:
            row = conn.execute("SELECT * FROM cheques WHERE id=?", (str(cheque_id),)).fetchone()
            if not row:
                raise ChequeValidationError("چک موردنظر برای لغو پیدا نشد.")
            record = dict(row)
            if record.get("status") == "cancelled":
                return record
            initial = INITIAL_STATUS.get(str(record.get("direction") or ""))
            if record.get("status") != initial or self._has_cheque_activity(conn, cheque_id):
                raise ChequeValidationError(
                    "چک پس از ثبت اولیه به جریان مالی یا چرخهٔ دیگری وارد شده و لغو خودکار آن ایمن نیست."
                )
            if not self._is_retryable_unlinked_record(conn, record):
                raise ChequeValidationError("سابقهٔ چک نشان می‌دهد این رکورد یک ثبت اولیهٔ دست‌نخورده نیست.")
            conn.execute(
                "UPDATE cheques SET status='cancelled',updated_at=?,updated_by_user_id=? WHERE id=?",
                (now, str(actor_user_id or ""), str(cheque_id)),
            )
            detail = str(note or "").strip()
            event_note = "لغو خودکار ثبت چک به‌دلیل شکست عملیات مالی: {}".format(detail[:300])
            conn.execute("""INSERT INTO cheque_status_events(
                id,cheque_id,from_status,to_status,event_at,actor_user_id,note
            ) VALUES(?,?,?,?,?,?,?)""", (
                _id(), str(cheque_id), initial, "cancelled", now,
                str(actor_user_id or ""), event_note,
            ))
        return self.get(cheque_id)

    def get(self, cheque_id):
        row = self.database.connection.execute(
            "SELECT * FROM cheques WHERE id=?", (str(cheque_id),)
        ).fetchone()
        return dict(row) if row else None

    @staticmethod
    def _assert_due_date_reached(cheque_row, operation_date=None):
        """Block every cheque lifecycle/status action until the due date (inclusive)."""
        due_date = _iso_date(cheque_row.get("due_date"), "تاریخ سررسید")
        today = date.today().isoformat()
        if today < due_date:
            raise ChequeValidationError(
                "تا تاریخ سررسید {} امکان انجام عملیات یا تغییر وضعیت این چک پیدا نشد.".format(due_date)
            )
        if operation_date:
            normalized_operation_date = _iso_date(operation_date, "تاریخ عملیات")
            if normalized_operation_date < due_date:
                raise ChequeValidationError(
                    "تاریخ عملیات نمی‌تواند پیش از تاریخ سررسید {} باشد.".format(due_date)
                )
        return True

    def validate_status_operation(self, cheque_id, operation_date=None):
        """Public preflight used by UI before it posts any accounting journal."""
        cheque = self.get(cheque_id)
        if not cheque:
            raise ChequeValidationError("چک موردنظر پیدا نشد.")
        self._assert_due_date_reached(cheque, operation_date)
        return cheque

    def list_cheques(self, direction="", status="", search="", due_from="", due_to="", cheque_id="",
                     limit=None, offset=0, statuses=None, exclude_statuses=None):
        clauses, params = [], []
        if cheque_id:
            clauses.append("id=?")
            params.append(str(cheque_id))
        if direction:
            if direction not in DIRECTIONS:
                raise ChequeValidationError("فیلتر نوع چک معتبر نیست.")
            clauses.append("direction=?")
            params.append(direction)
        all_statuses = set(sum((list(v) for v in STATUSES.values()), []))
        if status:
            valid_statuses = set(STATUSES.get(direction, ())) if direction else all_statuses
            if status not in valid_statuses:
                raise ChequeValidationError("فیلتر وضعیت چک معتبر نیست.")
            clauses.append("status=?")
            params.append(status)
        if statuses:
            selected_statuses = tuple(dict.fromkeys(str(item or "").strip() for item in statuses if str(item or "").strip()))
            invalid_statuses = set(selected_statuses) - all_statuses
            if invalid_statuses:
                raise ChequeValidationError("فهرست وضعیت‌های چک معتبر نیست.")
            if selected_statuses:
                placeholders = ",".join("?" for _ in selected_statuses)
                clauses.append("status IN ({})".format(placeholders))
                params.extend(selected_statuses)
        if exclude_statuses:
            excluded_statuses = tuple(dict.fromkeys(str(item or "").strip() for item in exclude_statuses if str(item or "").strip()))
            invalid_statuses = set(excluded_statuses) - all_statuses
            if invalid_statuses:
                raise ChequeValidationError("فهرست وضعیت‌های مستثنا معتبر نیست.")
            if excluded_statuses:
                placeholders = ",".join("?" for _ in excluded_statuses)
                clauses.append("status NOT IN ({})".format(placeholders))
                params.extend(excluded_statuses)
        if search:
            clauses.append("""rasme_search_matches(
                ?, cheque_number, sayadi_id, bank_name, party_name_snapshot,
                amount_minor, branch_name
            )=1""")
            params.append(str(search).strip())
        if due_from:
            clauses.append("due_date>=?")
            params.append(_iso_date(due_from, "ابتدای بازه سررسید"))
        if due_to:
            clauses.append("due_date<=?")
            params.append(_iso_date(due_to, "انتهای بازه سررسید"))
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        sql = "SELECT * FROM cheques{} ORDER BY due_date ASC,created_at DESC,id".format(where)
        if limit is not None:
            safe_limit = max(1, min(5000, int(limit)))
            safe_offset = max(0, int(offset or 0))
            sql += " LIMIT ? OFFSET ?"
            params.extend((safe_limit, safe_offset))
        rows = self.database.connection.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def get_status_counts(self):
        """Return register counters in one SQL aggregate without loading cheque rows."""
        row = self.database.connection.execute("""
            SELECT
                SUM(CASE WHEN direction='received' AND status<>'transferred' THEN 1 ELSE 0 END) AS received,
                SUM(CASE WHEN direction='issued' THEN 1 ELSE 0 END) AS issued,
                SUM(CASE WHEN status='transferred' THEN 1 ELSE 0 END) AS transferred,
                SUM(CASE WHEN status='in_clearing' THEN 1 ELSE 0 END) AS clearing,
                SUM(CASE WHEN status IN ('collected','collected_cash') THEN 1 ELSE 0 END) AS settled,
                SUM(CASE WHEN status='paid' THEN 1 ELSE 0 END) AS paid,
                SUM(CASE WHEN status='returned' THEN 1 ELSE 0 END) AS returned,
                SUM(CASE WHEN status='returned_delivered' THEN 1 ELSE 0 END) AS returned_delivered
            FROM cheques
        """).fetchone()
        return {key: int(row[key] or 0) for key in (
            "received", "issued", "transferred", "clearing", "settled", "paid",
            "returned", "returned_delivered",
        )}

    def allowed_transitions(self, cheque_id):
        record = self.get(cheque_id)
        if not record:
            raise ChequeValidationError("چک موردنظر پیدا نشد.")
        if date.today().isoformat() < str(record.get("due_date") or "9999-12-31"):
            return tuple()
        return tuple(TRANSITIONS[record["direction"]][record["status"]])

    def change_status(self, actor_user_id, cheque_id, new_status, note=""):
        new_status = str(new_status or "").strip()
        now = _now()
        try:
            with self.database.transaction() as conn:
                row = conn.execute("SELECT * FROM cheques WHERE id=?", (str(cheque_id),)).fetchone()
                if not row:
                    raise ChequeValidationError("چک موردنظر پیدا نشد.")
                self._assert_due_date_reached(dict(row))
                direction, old_status = row["direction"], row["status"]
                if new_status in ("in_clearing", "collected", "collected_cash", "returned", "paid"):
                    message = (
                        "پاس شدن چک صادرشده فقط از دکمهٔ «ثبت پاس شدن چک پرداختی» و همراه با سند بانکی قابل ثبت است."
                        if new_status == "paid" else
                        "این وضعیت فقط از مسیر اختصاصی عملیات چک و همراه با ثبت سوابق و سند مالی قابل ثبت است."
                    )
                    raise ChequeValidationError(message)
                if new_status not in TRANSITIONS[direction].get(old_status, ()):
                    raise ChequeValidationError("تغییر وضعیت از «{}» به «{}» مجاز نیست.".format(
                        STATUS_TITLES.get(old_status, old_status), STATUS_TITLES.get(new_status, new_status)))
                conn.execute(
                    "UPDATE cheques SET status=?,updated_at=?,updated_by_user_id=? WHERE id=?",
                    (new_status, now, str(actor_user_id or ""), str(cheque_id)),
                )
                if new_status == "returned" and old_status == "in_clearing":
                    conn.execute(
                        "UPDATE cheque_deposits SET status='returned',updated_at=? "
                        "WHERE cheque_id=? AND status='in_clearing'",
                        (now, str(cheque_id)),
                    )
                conn.execute("""INSERT INTO cheque_status_events(
                    id,cheque_id,from_status,to_status,event_at,actor_user_id,note
                ) VALUES(?,?,?,?,?,?,?)""", (
                    _id(), str(cheque_id), old_status, new_status, now,
                    str(actor_user_id or ""), str(note or "").strip(),
                ))
        except sqlite3.IntegrityError:
            raise ChequeValidationError("تغییر وضعیت چک ثبت نشد.")
        return self.get(cheque_id)

    def list_available_for_payment(self, currency_code=""):
        clauses = [
            "direction='received'", "status='received'", "current_holder_party_id=''",
            "EXISTS (SELECT 1 FROM cheque_financial_events e WHERE e.cheque_id=cheques.id AND e.component_type='cheque_received')",
        ]
        params = []
        if currency_code:
            clauses.append("currency_code=?")
            params.append(str(currency_code).upper())
        rows = self.database.connection.execute(
            "SELECT * FROM cheques WHERE {} ORDER BY due_date,created_at".format(" AND ".join(clauses)), params
        ).fetchall()
        return [dict(row) for row in rows]

    def list_available_for_receipt(self, party_id, currency_code=""):
        clauses = ["direction='received'", "status='transferred'", "current_holder_party_id=?"]
        params = [str(party_id or "")]
        if currency_code:
            clauses.append("currency_code=?")
            params.append(str(currency_code).upper())
        rows = self.database.connection.execute(
            "SELECT * FROM cheques WHERE {} ORDER BY due_date,created_at".format(" AND ".join(clauses)), params
        ).fetchall()
        return [dict(row) for row in rows]

    def _change_holder(self, actor_user_id, cheque_id, to_party_id, to_party_name,
                       cash_transaction_id="", note="", receive=False):
        now = _now()
        with self.database.transaction() as conn:
            row = conn.execute("SELECT * FROM cheques WHERE id=?", (str(cheque_id),)).fetchone()
            if not row:
                raise ChequeValidationError("چک انتخاب‌شده پیدا نشد.")
            if row["direction"] != "received":
                raise ChequeValidationError("فقط چک دریافتی ثبت‌شده قابل انتقال یا دریافت مجدد است.")
            self._assert_due_date_reached(dict(row))
            from_id = str(row["current_holder_party_id"] or "")
            from_name = str(row["current_holder_name_snapshot"] or "فروشگاه")
            old_status = str(row["status"])
            if receive:
                if old_status != "transferred" or from_id != str(to_party_id or ""):
                    raise ChequeValidationError("چک انتخابی در اختیار این طرف حساب ثبت نشده است.")
                new_status = "received"
                next_holder_id, next_holder_name = "", "فروشگاه"
            else:
                if old_status != "received" or from_id:
                    raise ChequeValidationError("چک انتخابی اکنون در اختیار فروشگاه نیست یا قابل انتقال نیست.")
                new_status = "transferred"
                next_holder_id, next_holder_name = str(to_party_id or ""), str(to_party_name or "طرف حساب")
                if not next_holder_id:
                    raise ChequeValidationError("برای انتقال چک، گیرنده باید مشخص باشد.")
            conn.execute("""UPDATE cheques SET status=?,current_holder_party_id=?,
                current_holder_name_snapshot=?,updated_at=?,updated_by_user_id=? WHERE id=?""",
                (new_status, next_holder_id, next_holder_name, now, str(actor_user_id or ""), str(cheque_id)))
            conn.execute("""INSERT INTO cheque_status_events(
                id,cheque_id,from_status,to_status,event_at,actor_user_id,note
            ) VALUES(?,?,?,?,?,?,?)""", (
                _id(), str(cheque_id), old_status, new_status, now,
                str(actor_user_id or ""), str(note or "").strip()))
            conn.execute("""INSERT INTO cheque_holder_events(
                id,cheque_id,from_holder_party_id,from_holder_name_snapshot,
                to_holder_party_id,to_holder_name_snapshot,event_at,actor_user_id,cash_transaction_id,note
            ) VALUES(?,?,?,?,?,?,?,?,?,?)""", (
                _id(), str(cheque_id), from_id, from_name, next_holder_id, next_holder_name,
                now, str(actor_user_id or ""), str(cash_transaction_id or ""), str(note or "")))
        return self.get(cheque_id)

    def transfer_to_party(self, actor_user_id, cheque_id, party_id, party_name,
                          cash_transaction_id="", note=""):
        return self._change_holder(actor_user_id, cheque_id, party_id, party_name,
                                   cash_transaction_id, note, receive=False)

    def receive_from_party(self, actor_user_id, cheque_id, party_id, cash_transaction_id="", note=""):
        return self._change_holder(actor_user_id, cheque_id, party_id, "فروشگاه",
                                   cash_transaction_id, note, receive=True)


    def list_unlinked_received_for_receipt(self, party_id, currency_code=""):
        """Legacy received cheque registered in the cheque book but not yet posted to a receipt."""
        clauses = [
            "c.direction='received'", "c.status='received'", "c.current_holder_party_id=''",
            "c.party_id=?",
            "NOT EXISTS (SELECT 1 FROM cheque_financial_events e WHERE e.cheque_id=c.id AND e.component_type='cheque_received')",
        ]
        params = [str(party_id or "")]
        if currency_code:
            clauses.append("c.currency_code=?")
            params.append(str(currency_code).upper())
        rows = self.database.connection.execute(
            "SELECT c.* FROM cheques c WHERE {} ORDER BY c.due_date,c.created_at".format(" AND ".join(clauses)), params
        ).fetchall()
        return [dict(row) for row in rows]

    def list_unlinked_issued_for_payment(self, party_id="", currency_code=""):
        """Legacy issued cheque not yet attached to a posted payment voucher."""
        clauses = [
            "c.direction='issued'", "c.status='issued'",
            "NOT EXISTS (SELECT 1 FROM cheque_financial_events e WHERE e.cheque_id=c.id AND e.component_type='cheque_issued')",
        ]
        params = []
        if party_id:
            clauses.append("c.party_id=?")
            params.append(str(party_id))
        else:
            clauses.append("c.party_id=''")
        if currency_code:
            clauses.append("c.currency_code=?")
            params.append(str(currency_code).upper())
        rows = self.database.connection.execute(
            "SELECT c.* FROM cheques c WHERE {} ORDER BY c.due_date,c.created_at".format(" AND ".join(clauses)), params
        ).fetchall()
        return [dict(row) for row in rows]

    def finalize_financial_components(self, actor_user_id, actions, cash_transaction_id):
        """Atomically connect every cheque row to its posted receipt/payment.

        Handoffs (store -> counterparty or counterparty -> store) and initial
        financial links are committed together in the cheque database. The
        caller reverses the financial journal if this transaction fails.
        """
        action_rows = list(actions or ())
        if not action_rows:
            return []
        now = _now()
        completed = []
        with self.database.transaction() as conn:
            for action in action_rows:
                item = dict(action or {})
                cheque_id = str(item.get("cheque_id") or "")
                action_name = str(item.get("action") or "")
                row = conn.execute("SELECT * FROM cheques WHERE id=?", (cheque_id,)).fetchone()
                if not row:
                    raise ChequeValidationError("چک انتخاب‌شده دیگر در دفتر چک پیدا نشد.")
                current = dict(row)
                note = str(item.get("note") or "").strip()
                component_type = ""
                if action_name in ("transfer", "receive_back"):
                    self._assert_due_date_reached(current)
                expected_amount = item.get("amount_minor")
                if expected_amount is not None and int(expected_amount) != int(current["amount_minor"]):
                    raise ChequeValidationError("مبلغ جزء چک با مبلغ ثبت‌شده در دفتر چک یکسان نیست.")
                expected_currency = str(item.get("currency_code") or current["currency_code"]).upper()
                if expected_currency != str(current["currency_code"]).upper():
                    raise ChequeValidationError("واحد پول جزء چک با دفتر چک یکسان نیست.")
                if action_name == "link_received":
                    if current["direction"] != "received" or current["status"] != "received" or current["current_holder_party_id"]:
                        raise ChequeValidationError("چک دریافتی برای ثبت در سند دریافت در اختیار فروشگاه نیست.")
                    expected_party = str(item.get("party_id") or "")
                    if expected_party and str(current["party_id"] or "") != expected_party:
                        raise ChequeValidationError("چک دریافتی متعلق به طرف حساب انتخاب‌شده نیست.")
                    exists = conn.execute("SELECT 1 FROM cheque_financial_events WHERE cheque_id=? AND component_type='cheque_received'", (cheque_id,)).fetchone()
                    if exists:
                        raise ChequeValidationError("این چک قبلاً در یک سند دریافت مالی ثبت شده است.")
                    component_type = "cheque_received"
                elif action_name == "link_issued":
                    if current["direction"] != "issued" or current["status"] != "issued":
                        raise ChequeValidationError("چک پرداختی برای ثبت در سند پرداخت آماده نیست.")
                    exists = conn.execute("SELECT 1 FROM cheque_financial_events WHERE cheque_id=? AND component_type='cheque_issued'", (cheque_id,)).fetchone()
                    if exists:
                        raise ChequeValidationError("این چک قبلاً به یک سند پرداخت متصل شده است.")
                    expected_party = str(item.get("party_id") or "")
                    if expected_party and str(current["party_id"] or "") != expected_party:
                        raise ChequeValidationError("چک پرداختی متعلق به طرف حساب انتخاب‌شده نیست.")
                    component_type = "cheque_issued"
                elif action_name == "transfer":
                    target_id = str(item.get("party_id") or "")
                    target_name = str(item.get("party_name") or "طرف حساب")
                    if current["direction"] != "received" or current["status"] != "received" or current["current_holder_party_id"]:
                        raise ChequeValidationError("چک انتخابی دیگر در اختیار فروشگاه نیست یا قبلاً واگذار شده است.")
                    if not target_id:
                        raise ChequeValidationError("برای واگذاری چک، طرف حساب باید مشخص باشد.")
                    conn.execute("UPDATE cheques SET status='transferred',current_holder_party_id=?,current_holder_name_snapshot=?,updated_at=?,updated_by_user_id=? WHERE id=?",
                                 (target_id, target_name, now, str(actor_user_id or ""), cheque_id))
                    conn.execute("INSERT INTO cheque_status_events(id,cheque_id,from_status,to_status,event_at,actor_user_id,note) VALUES(?,?,?,?,?,?,?)",
                                 (_id(), cheque_id, current["status"], "transferred", now, str(actor_user_id or ""), note or "واگذاری در سند پرداخت"))
                    conn.execute("""INSERT INTO cheque_holder_events(
                        id,cheque_id,from_holder_party_id,from_holder_name_snapshot,
                        to_holder_party_id,to_holder_name_snapshot,event_at,actor_user_id,cash_transaction_id,note
                    ) VALUES(?,?,?,?,?,?,?,?,?,?)""", (
                        _id(), cheque_id, str(current["current_holder_party_id"] or ""),
                        str(current["current_holder_name_snapshot"] or "فروشگاه"), target_id,
                        target_name, now, str(actor_user_id or ""), str(cash_transaction_id), note or "واگذاری در سند پرداخت"))
                    component_type = "cheque_transfer"
                elif action_name == "receive_back":
                    source_id = str(item.get("party_id") or "")
                    if current["direction"] != "received" or current["status"] != "transferred" or str(current["current_holder_party_id"] or "") != source_id:
                        raise ChequeValidationError("چک انتخابی در اختیار طرف حسابی که انتخاب شده نیست.")
                    conn.execute("UPDATE cheques SET status='received',current_holder_party_id='',current_holder_name_snapshot='فروشگاه',updated_at=?,updated_by_user_id=? WHERE id=?",
                                 (now, str(actor_user_id or ""), cheque_id))
                    conn.execute("INSERT INTO cheque_status_events(id,cheque_id,from_status,to_status,event_at,actor_user_id,note) VALUES(?,?,?,?,?,?,?)",
                                 (_id(), cheque_id, current["status"], "received", now, str(actor_user_id or ""), note or "دریافت مجدد چک از طرف حساب"))
                    conn.execute("""INSERT INTO cheque_holder_events(
                        id,cheque_id,from_holder_party_id,from_holder_name_snapshot,
                        to_holder_party_id,to_holder_name_snapshot,event_at,actor_user_id,cash_transaction_id,note
                    ) VALUES(?,?,?,?,?,?,?,?,?,?)""", (
                        _id(), cheque_id, source_id, str(current["current_holder_name_snapshot"] or "طرف حساب"),
                        "", "فروشگاه", now, str(actor_user_id or ""), str(cash_transaction_id), note or "دریافت مجدد چک"))
                    component_type = "cheque_return"
                else:
                    raise ChequeValidationError("نوع اتصال چک به سند مالی معتبر نیست.")
                conn.execute("""INSERT INTO cheque_financial_events(
                    id,cheque_id,cash_transaction_id,component_type,event_at,actor_user_id,note
                ) VALUES(?,?,?,?,?,?,?)""", (
                    _id(), cheque_id, str(cash_transaction_id), component_type,
                    now, str(actor_user_id or ""), note))
                completed.append(self.get(cheque_id))
        return completed

    def get_holder_history(self, cheque_id):
        if not self.get(cheque_id):
            raise ChequeValidationError("چک موردنظر پیدا نشد.")
        rows = self.database.connection.execute(
            "SELECT * FROM cheque_holder_events WHERE cheque_id=? ORDER BY event_at,id", (str(cheque_id),)
        ).fetchall()
        return [dict(row) for row in rows]

    def get_history(self, cheque_id):
        if not self.get(cheque_id):
            raise ChequeValidationError("چک موردنظر پیدا نشد.")
        rows = self.database.connection.execute(
            "SELECT * FROM cheque_status_events WHERE cheque_id=? ORDER BY event_at,id",
            (str(cheque_id),),
        ).fetchall()
        return [dict(row) for row in rows]

    def cheque_return_requires_journal(self, cheque_id):
        row = self.database.connection.execute(
            "SELECT direction FROM cheques WHERE id=?", (str(cheque_id),)
        ).fetchone()
        if not row:
            raise ChequeValidationError("چک موردنظر پیدا نشد.")
        component = "cheque_received" if row["direction"] == "received" else "cheque_issued"
        return bool(self.database.connection.execute(
            "SELECT 1 FROM cheque_financial_events WHERE cheque_id=? AND component_type=? LIMIT 1",
            (str(cheque_id), component),
        ).fetchone())

    def get_return_history(self, cheque_id):
        if not self.get(cheque_id):
            raise ChequeValidationError("چک موردنظر پیدا نشد.")
        rows = self.database.connection.execute(
            "SELECT * FROM cheque_return_events WHERE cheque_id=? ORDER BY returned_at,id",
            (str(cheque_id),),
        ).fetchall()
        return [dict(row) for row in rows]

    def get_return_delivery_history(self, cheque_id):
        if not self.get(cheque_id):
            raise ChequeValidationError("چک موردنظر پیدا نشد.")
        rows = self.database.connection.execute(
            "SELECT * FROM cheque_return_delivery_events WHERE cheque_id=? ORDER BY handed_over_at,id",
            (str(cheque_id),),
        ).fetchall()
        return [dict(row) for row in rows]

    def record_return_delivery(self, actor_user_id, cheque_id, handover_date, note=""):
        """Record physical handover of a bank-returned incoming cheque to its issuer."""
        if not actor_user_id:
            raise ChequeValidationError("کاربر تحویل‌دهنده چک مشخص نیست.")
        handover_date = _iso_date(handover_date, "تاریخ عودت چک")
        if date.fromisoformat(handover_date) > date.today():
            raise ChequeValidationError("تاریخ عودت چک نمی‌تواند در آینده باشد.")
        now = _now()
        event_id = _id()
        with self.database.transaction() as conn:
            row = conn.execute("SELECT * FROM cheques WHERE id=?", (str(cheque_id),)).fetchone()
            if not row:
                raise ChequeValidationError("چک موردنظر پیدا نشد.")
            existing = conn.execute(
                "SELECT 1 FROM cheque_return_delivery_events WHERE cheque_id=?", (str(cheque_id),),
            ).fetchone()
            if existing:
                raise ChequeValidationError("عودت این چک قبلاً ثبت شده است.")
            if row["direction"] != "received" or row["status"] != "returned":
                raise ChequeValidationError("فقط چک دریافتیِ برگشت‌خورده و هنوز عودت‌داده‌نشده قابل تحویل به صادرکننده است.")
            if not str(row["party_id"] or "").strip():
                raise ChequeValidationError("صادرکنندهٔ اصلی چک به‌عنوان طرف حساب ثبت نشده است؛ تحویل فیزیکی بدون گیرندهٔ مشخص مجاز نیست.")
            return_row = conn.execute(
                "SELECT return_date FROM cheque_return_events WHERE cheque_id=? ORDER BY returned_at DESC LIMIT 1",
                (str(cheque_id),),
            ).fetchone()
            if not return_row:
                raise ChequeValidationError("سابقهٔ برگشت بانکی این چک پیدا نشد.")
            if handover_date < str(return_row["return_date"]):
                raise ChequeValidationError("تاریخ عودت فیزیکی نمی‌تواند قبل از تاریخ برگشت بانکی باشد.")
            receipt_no = "CR-{}-{}".format(handover_date.replace("-", ""), event_id[:8].upper())
            recipient_id = str(row["party_id"] or "")
            recipient_name = str(row["party_name_snapshot"] or "صادرکنندهٔ چک")
            conn.execute("""INSERT INTO cheque_return_delivery_events(
                id,cheque_id,receipt_no,handover_date,handed_over_at,actor_user_id,
                recipient_party_id,recipient_name_snapshot,note
            ) VALUES(?,?,?,?,?,?,?,?,?)""", (
                event_id, str(cheque_id), receipt_no, handover_date, now,
                str(actor_user_id), recipient_id, recipient_name, str(note or "").strip(),
            ))
            conn.execute(
                "UPDATE cheques SET status='returned_delivered',updated_at=?,updated_by_user_id=? WHERE id=?",
                (now, str(actor_user_id), str(cheque_id)),
            )
            conn.execute("""INSERT INTO cheque_status_events(
                id,cheque_id,from_status,to_status,event_at,actor_user_id,note
            ) VALUES(?,?,?,?,?,?,?)""", (
                _id(), str(cheque_id), "returned", "returned_delivered", now,
                str(actor_user_id), "چک برگشتی به صادرکننده عودت داده شد | رسید {} | {}".format(
                    receipt_no, str(note or "").strip(),
                ),
            ))
        return self.get_return_delivery(cheque_id)

    def get_return_delivery(self, cheque_id):
        row = self.database.connection.execute(
            "SELECT * FROM cheque_return_delivery_events WHERE cheque_id=?", (str(cheque_id),),
        ).fetchone()
        return dict(row) if row else None

    def record_return(self, actor_user_id, cheque_id, return_date, reason, accounting_journal_id=""):
        """Record a bounced cheque, with a required reversal journal when linked financially."""
        reason = str(reason or "").strip()
        if not actor_user_id:
            raise ChequeValidationError("کاربر ثبت‌کننده برگشت چک مشخص نیست.")
        if not reason:
            raise ChequeValidationError("علت برگشت چک الزامی است.")
        return_date = _iso_date(return_date, "تاریخ برگشت چک")
        now = _now()
        journal_id = str(accounting_journal_id or "").strip()
        with self.database.transaction() as conn:
            row = conn.execute("SELECT * FROM cheques WHERE id=?", (str(cheque_id),)).fetchone()
            if not row:
                raise ChequeValidationError("چک موردنظر پیدا نشد.")
            self._assert_due_date_reached(dict(row), return_date)
            if row["status"] in ("collected", "collected_cash", "paid", "cancelled", "returned"):
                raise ChequeValidationError("وضعیت فعلی چک برای ثبت برگشت جدید مجاز نیست.")
            component = "cheque_received" if row["direction"] == "received" else "cheque_issued"
            linked = conn.execute(
                "SELECT 1 FROM cheque_financial_events WHERE cheque_id=? AND component_type=? LIMIT 1",
                (str(cheque_id), component),
            ).fetchone()
            if linked and not journal_id:
                raise ChequeValidationError("برای برگشت این چک باید سند اصلاح حسابداری ثبت شود.")
            if journal_id:
                prior = conn.execute(
                    "SELECT 1 FROM cheque_return_events WHERE accounting_journal_id=?",
                    (journal_id,),
                ).fetchone()
                if prior:
                    raise ChequeValidationError("این سند حسابداری قبلاً برای برگشت چک استفاده شده است.")
            old_status = str(row["status"])
            conn.execute("UPDATE cheques SET status='returned',updated_at=?,updated_by_user_id=? WHERE id=?",
                         (now, str(actor_user_id or ""), str(cheque_id)))
            if old_status == "in_clearing":
                conn.execute("UPDATE cheque_deposits SET status='returned',updated_at=? WHERE cheque_id=? AND status='in_clearing'",
                             (now, str(cheque_id)))
            conn.execute("""INSERT INTO cheque_return_events(
                id,cheque_id,return_date,returned_at,actor_user_id,reason,accounting_journal_id
            ) VALUES(?,?,?,?,?,?,?)""", (
                _id(), str(cheque_id), return_date, now, str(actor_user_id or ""), reason, journal_id,
            ))
            conn.execute("""INSERT INTO cheque_status_events(
                id,cheque_id,from_status,to_status,event_at,actor_user_id,note
            ) VALUES(?,?,?,?,?,?,?)""", (
                _id(), str(cheque_id), old_status, "returned", now, str(actor_user_id or ""),
                "برگشت چک: {}{}".format(reason, " | سند اصلاحی: " + journal_id if journal_id else ""),
            ))
        return self.get(cheque_id)

    @guard_document("cheques", "cheque_id", ChequeValidationError, date_column="issue_date")
    def update_cheque(self, actor_user_id, cheque_id, payload, reason):
        """Edit cheque particulars while preserving a complete before/after audit.

        Financially material fields are locked once the cheque has been linked to
        a receipt/payment, because changing them without a correcting journal
        would make the cheque register disagree with the general ledger.
        """
        reason = str(reason or "").strip()
        if not reason:
            raise ChequeValidationError("علت اصلاح چک را وارد کنید.")
        current = self.get(cheque_id)
        if not current:
            raise ChequeValidationError("چک موردنظر پیدا نشد.")
        if current["status"] in ("collected", "collected_cash", "paid", "cancelled"):
            raise ChequeValidationError("چک وصول‌شده، پاس‌شده یا باطل‌شده از این مسیر قابل ویرایش نیست؛ اصلاح آن به سند اصلاحی نیاز دارد.")
        normalized = self._normalize_payload(payload)
        linked = self.database.connection.execute(
            "SELECT COUNT(*) FROM cheque_financial_events WHERE cheque_id=?", (str(cheque_id),)
        ).fetchone()[0]
        if linked:
            protected = ("direction", "party_id", "party_name_snapshot", "amount_minor", "currency_code")
            changed = [key for key in protected if normalized.get(key) != current.get(key)]
            if changed:
                raise ChequeValidationError(
                    "این چک قبلاً به سند دریافت یا پرداخت متصل شده است؛ تغییر نوع، طرف حساب، مبلغ یا واحد پول بدون سند اصلاحی مجاز نیست. سایر اطلاعات قابل اصلاح‌اند."
                )
        now = _now()
        updated = dict(current)
        for key in ("direction", "cheque_number", "bank_name", "branch_name", "party_id",
                    "party_name_snapshot", "financial_account_id", "amount_minor", "currency_code",
                    "issue_date", "due_date", "description", "sayadi_id"):
            updated[key] = normalized[key]
        try:
            with self.database.transaction() as conn:
                current_holder_name = current["current_holder_name_snapshot"]
                if current["direction"] == "received" and not current["current_holder_party_id"]:
                    current_holder_name = "فروشگاه"
                elif normalized["direction"] == "issued":
                    current_holder_name = normalized["party_name_snapshot"]
                conn.execute("""UPDATE cheques SET direction=?,cheque_number=?,bank_name=?,branch_name=?,
                    party_id=?,party_name_snapshot=?,financial_account_id=?,amount_minor=?,currency_code=?,
                    issue_date=?,due_date=?,description=?,sayadi_id=?,current_holder_name_snapshot=?,updated_at=?,updated_by_user_id=?
                    WHERE id=?""", (
                    updated["direction"], updated["cheque_number"], updated["bank_name"],
                    updated["branch_name"], updated["party_id"], updated["party_name_snapshot"],
                    updated["financial_account_id"], updated["amount_minor"], updated["currency_code"],
                    updated["issue_date"], updated["due_date"], updated["description"],
                    updated["sayadi_id"], current_holder_name, now, str(actor_user_id or ""), str(cheque_id),
                ))
                conn.execute("""INSERT INTO cheque_edit_events(
                    id,cheque_id,edited_at,actor_user_id,reason,before_json,after_json
                ) VALUES(?,?,?,?,?,?,?)""", (
                    _id(), str(cheque_id), now, str(actor_user_id or ""), reason,
                    json.dumps(current, ensure_ascii=False, sort_keys=True, default=str),
                    json.dumps(updated, ensure_ascii=False, sort_keys=True, default=str),
                ))
                conn.execute("""INSERT INTO cheque_status_events(
                    id,cheque_id,from_status,to_status,event_at,actor_user_id,note
                ) VALUES(?,?,?,?,?,?,?)""", (
                    _id(), str(cheque_id), current["status"], current["status"], now,
                    str(actor_user_id or ""), "اصلاح اطلاعات چک: " + reason[:450],
                ))
        except sqlite3.IntegrityError as exc:
            message = str(exc)
            if "cheques.sayadi_id" in message:
                raise ChequeValidationError("شناسهٔ صیادی واردشده متعلق به چک دیگری است؛ اصلاح انجام نشد.")
            if "cheques.id" in message:
                raise ChequeValidationError("شناسهٔ داخلی چک تکراری است؛ اصلاح انجام نشد.")
            if "UNIQUE" in message.upper():
                raise ChequeValidationError(
                    "اصلاح چک با قید یکتایی دیگری برخورد کرد: {}".format(message[:220])
                )
            raise ChequeValidationError("اصلاح اطلاعات چک ثبت نشد: {}".format(message[:180]))
        return self.get(cheque_id)

    def get_edit_history(self, cheque_id):
        if not self.get(cheque_id):
            raise ChequeValidationError("چک موردنظر پیدا نشد.")
        rows = self.database.connection.execute(
            "SELECT * FROM cheque_edit_events WHERE cheque_id=? ORDER BY edited_at,id",
            (str(cheque_id),),
        ).fetchall()
        return [dict(row) for row in rows]

    def get_financial_history(self, cheque_id):
        """Return audited links between a cheque and its financial documents."""
        if not self.get(cheque_id):
            raise ChequeValidationError("چک موردنظر پیدا نشد.")
        rows = self.database.connection.execute(
            "SELECT * FROM cheque_financial_events WHERE cheque_id=? ORDER BY event_at,id",
            (str(cheque_id),),
        ).fetchall()
        return [dict(row) for row in rows]

    def start_bank_deposit(self, actor_user_id, cheque_id, bank_account_id, deposit_date, note=""):
        """Register a received cheque at a chosen bank without increasing bank balance."""
        bank_account_id = str(bank_account_id or "").strip()
        if not actor_user_id:
            raise ChequeValidationError("کاربر ثبت‌کننده خواباندن چک مشخص نیست.")
        if not bank_account_id:
            raise ChequeValidationError("حساب بانکی مقصد را انتخاب کنید.")
        normalized_date = _iso_date(deposit_date, "تاریخ خواباندن چک")
        now = _now()
        deposit_id = _id()
        with self.database.transaction() as conn:
            row = conn.execute("SELECT * FROM cheques WHERE id=?", (str(cheque_id),)).fetchone()
            if not row:
                raise ChequeValidationError("چک موردنظر پیدا نشد.")
            self._assert_due_date_reached(dict(row), normalized_date)
            if row["direction"] != "received" or row["status"] != "received":
                raise ChequeValidationError("فقط چک دریافتیِ هنوز برگشت‌نخورده و در اختیار فروشگاه قابل خواباندن به بانک است.")
            linked = conn.execute(
                "SELECT 1 FROM cheque_financial_events WHERE cheque_id=? AND component_type='cheque_received' LIMIT 1",
                (str(cheque_id),),
            ).fetchone()
            if not linked:
                raise ChequeValidationError("این چک هنوز به سند دریافت مالی متصل نشده است؛ ابتدا آن را در فرم دریافت ثبت کنید.")
            if row["current_holder_party_id"]:
                raise ChequeValidationError("این چک در اختیار فروشگاه نیست و قابل ارائه به بانک نیست.")
            active = conn.execute(
                "SELECT id FROM cheque_deposits WHERE cheque_id=? AND status='in_clearing'",
                (str(cheque_id),),
            ).fetchone()
            if active:
                raise ChequeValidationError("این چک هم‌اکنون در جریان وصول بانکی است.")
            conn.execute("""INSERT INTO cheque_deposits(
                id,cheque_id,bank_account_id,amount_minor,currency_code,status,deposit_date,
                deposited_at,deposited_by_user_id,note,created_at,updated_at
            ) VALUES(?,?,?,?,?,'in_clearing',?,?,?,?,?,?)""", (
                deposit_id, str(cheque_id), bank_account_id, int(row["amount_minor"]),
                row["currency_code"], normalized_date, now, str(actor_user_id or ""),
                str(note or "").strip(), now, now,
            ))
            old_status = str(row["status"])
            conn.execute("UPDATE cheques SET status='in_clearing',financial_account_id=?,updated_at=?,updated_by_user_id=? WHERE id=?",
                         (bank_account_id, now, str(actor_user_id or ""), str(cheque_id)))
            conn.execute("""INSERT INTO cheque_status_events(
                id,cheque_id,from_status,to_status,event_at,actor_user_id,note
            ) VALUES(?,?,?,?,?,?,?)""", (
                _id(), str(cheque_id), old_status, "in_clearing", now, str(actor_user_id or ""),
                "تحویل به بانک برای وصول؛ بدون افزایش موجودی بانک",
            ))
        return self.get_deposit(deposit_id)

    def get_deposit(self, deposit_id):
        row = self.database.connection.execute(
            "SELECT * FROM cheque_deposits WHERE id=?", (str(deposit_id),)
        ).fetchone()
        return dict(row) if row else None

    def get_active_deposit_for_cheque(self, cheque_id):
        row = self.database.connection.execute(
            "SELECT * FROM cheque_deposits WHERE cheque_id=? AND status='in_clearing' ORDER BY created_at DESC LIMIT 1",
            (str(cheque_id),),
        ).fetchone()
        return dict(row) if row else None

    def list_deposits(self, status="in_clearing", search=""):
        clauses, params = [], []
        if status:
            if status not in ("in_clearing", "collected", "returned"):
                raise ChequeValidationError("وضعیت خواباندن چک معتبر نیست.")
            clauses.append("d.status=?")
            params.append(status)
        if search:
            token = "%{}%".format(to_standard_digits(str(search).strip()))
            clauses.append("(c.cheque_number LIKE ? OR c.sayadi_id LIKE ? OR c.bank_name LIKE ? OR c.party_name_snapshot LIKE ?)")
            params.extend((token, token, token, token))
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        rows = self.database.connection.execute(
            "SELECT d.*,c.cheque_number,c.bank_name,c.party_name_snapshot,c.direction "
            "FROM cheque_deposits d JOIN cheques c ON c.id=d.cheque_id" + where +
            " ORDER BY d.deposit_date,d.created_at", params,
        ).fetchall()
        return [dict(row) for row in rows]

    def list_bank_activity_events(self, bank_account_id, start_date="", end_date=""):
        """Return cheque lifecycle events associated with one bank account.

        These are informational rows for the bank report. They must not be added
        to bank inflow/outflow totals because their actual monetary effect, when
        any, is already represented by the linked posted accounting journal.
        """
        account_id = str(bank_account_id or "").strip()
        if not account_id:
            return []
        start_value = _iso_date(start_date, "ابتدای بازه گزارش") if start_date else ""
        end_value = _iso_date(end_date, "انتهای بازه گزارش") if end_date else ""
        if start_value and end_value and start_value > end_value:
            raise ChequeValidationError("ابتدای بازه گزارش نباید بعد از انتهای آن باشد.")

        # Keep date filtering inside SQLite instead of fetching the complete
        # lifetime history and discarding out-of-range events in Python. This
        # matters for accounts with many years of cheque lifecycle records.
        queries = [
            ("issued", "c.issue_date", """SELECT c.id AS cheque_id,c.id AS event_id,c.cheque_number,c.party_name_snapshot,c.bank_name,
                    c.amount_minor,c.currency_code,c.issue_date AS event_date,c.issue_date,c.due_date,c.status,c.direction,
                    '' AS journal_id,'' AS reference_no,'' AS note,
                    'صدور چک پرداختی' AS event_title
                FROM cheques c
                WHERE c.direction='issued' AND c.financial_account_id=?"""),
            ("deposit", "d.deposit_date", """SELECT c.id AS cheque_id,d.id AS event_id,c.cheque_number,c.party_name_snapshot,c.bank_name,
                    d.amount_minor,d.currency_code,d.deposit_date AS event_date,c.issue_date,c.due_date,d.status,c.direction,
                    COALESCE(d.accounting_journal_id,'') AS journal_id,'' AS reference_no,d.note,
                    'تحویل چک دریافتی به بانک' AS event_title
                FROM cheque_deposits d JOIN cheques c ON c.id=d.cheque_id
                WHERE d.bank_account_id=?"""),
            ("settlement", "s.settlement_date", """SELECT c.id AS cheque_id,s.id AS event_id,c.cheque_number,c.party_name_snapshot,c.bank_name,
                    s.amount_minor,s.currency_code,s.settlement_date AS event_date,c.issue_date,c.due_date,c.status,c.direction,
                    s.accounting_journal_id AS journal_id,'' AS reference_no,s.note,
                    CASE WHEN s.settlement_type='bank' THEN 'وصول چک دریافتی در بانک'
                         ELSE 'وصول نقدی چک' END AS event_title
                FROM cheque_settlement_events s JOIN cheques c ON c.id=s.cheque_id
                WHERE s.financial_account_id=?"""),
            ("issued_pass", "p.pass_date", """SELECT c.id AS cheque_id,p.id AS event_id,c.cheque_number,c.party_name_snapshot,c.bank_name,
                    p.amount_minor,p.currency_code,p.pass_date AS event_date,c.issue_date,c.due_date,c.status,c.direction,
                    p.accounting_journal_id AS journal_id,p.bank_reference AS reference_no,p.note,
                    'پاس شدن چک صادرشده' AS event_title
                FROM cheque_issued_pass_events p JOIN cheques c ON c.id=p.cheque_id
                WHERE p.financial_account_id=?"""),
            ("return", "r.return_date", """SELECT c.id AS cheque_id,r.id AS event_id,c.cheque_number,c.party_name_snapshot,c.bank_name,
                    c.amount_minor,c.currency_code,r.return_date AS event_date,c.issue_date,c.due_date,c.status,c.direction,
                    COALESCE(r.accounting_journal_id,'') AS journal_id,'' AS reference_no,r.reason AS note,
                    'ثبت برگشت چک' AS event_title
                FROM cheque_return_events r JOIN cheques c ON c.id=r.cheque_id
                WHERE COALESCE(NULLIF(c.financial_account_id,''),
                    (SELECT d.bank_account_id FROM cheque_deposits d WHERE d.cheque_id=c.id
                     ORDER BY d.created_at DESC LIMIT 1),'')=?"""),
        ]
        result = []
        for event_kind, date_expression, sql in queries:
            params = [account_id]
            # Values are ISO dates (YYYY-MM-DD), so lexical comparison is
            # chronologically correct and can be served by suitable indexes.
            if start_value:
                sql += " AND {} >= ?".format(date_expression)
                params.append(start_value)
            if end_value:
                end_exclusive = (date.fromisoformat(end_value) + timedelta(days=1)).isoformat()
                sql += " AND {} < ?".format(date_expression)
                params.append(end_exclusive)
            rows = self.database.connection.execute(sql, tuple(params)).fetchall()
            for raw in rows:
                item = dict(raw)
                event_date = str(item.get("event_date") or "")[:10]
                item["event_kind"] = event_kind
                item["event_date"] = event_date
                item["bank_account_id"] = account_id
                result.append(item)
        result.sort(key=lambda item: (item.get("event_date") or "", item.get("cheque_id") or "", item.get("event_kind") or ""), reverse=True)
        return result

    def record_cash_collection(self, actor_user_id, cheque_id, cash_account_id, settlement_date, journal_id, note=""):
        """Record an actually cashed cheque in a cashbox after the ledger journal posts."""
        cash_account_id = str(cash_account_id or "").strip()
        journal_id = str(journal_id or "").strip()
        if not actor_user_id:
            raise ChequeValidationError("کاربر ثبت‌کننده وصول نقدی مشخص نیست.")
        if not cash_account_id or not journal_id:
            raise ChequeValidationError("صندوق مقصد و سند حسابداری وصول نقدی الزامی است.")
        normalized_date = _iso_date(settlement_date, "تاریخ وصول نقدی")
        now = _now()
        with self.database.transaction() as conn:
            row = conn.execute("SELECT * FROM cheques WHERE id=?", (str(cheque_id),)).fetchone()
            if not row:
                raise ChequeValidationError("چک موردنظر پیدا نشد.")
            self._assert_due_date_reached(dict(row), normalized_date)
            if row["direction"] != "received" or row["status"] != "received":
                raise ChequeValidationError("فقط چک دریافتیِ هنوز برگشت‌نخورده و وصول‌نشده قابل وصول نقدی است.")
            linked = conn.execute(
                "SELECT 1 FROM cheque_financial_events WHERE cheque_id=? AND component_type='cheque_received' LIMIT 1",
                (str(cheque_id),),
            ).fetchone()
            if not linked:
                raise ChequeValidationError("این چک هنوز به سند دریافت مالی متصل نشده است؛ ابتدا آن را در فرم دریافت ثبت کنید.")
            if row["current_holder_party_id"]:
                raise ChequeValidationError("چک در اختیار فروشگاه نیست.")
            existing = conn.execute(
                "SELECT id FROM cheque_settlement_events WHERE cheque_id=?", (str(cheque_id),)
            ).fetchone()
            if existing:
                raise ChequeValidationError("برای این چک قبلاً عملیات وصول ثبت شده است.")
            conn.execute("""INSERT INTO cheque_settlement_events(
                id,cheque_id,settlement_type,financial_account_id,amount_minor,currency_code,
                settlement_date,settled_at,actor_user_id,accounting_journal_id,note
            ) VALUES(?,?,'cash',?,?,?,?,?,?,?,?)""", (
                _id(), str(cheque_id), cash_account_id, int(row["amount_minor"]),
                row["currency_code"], normalized_date, now, str(actor_user_id or ""), journal_id,
                str(note or "").strip(),
            ))
            old_status = str(row["status"])
            conn.execute("UPDATE cheques SET status='collected_cash',financial_account_id=?,updated_at=?,updated_by_user_id=? WHERE id=?",
                         (cash_account_id, now, str(actor_user_id or ""), str(cheque_id)))
            conn.execute("""INSERT INTO cheque_status_events(
                id,cheque_id,from_status,to_status,event_at,actor_user_id,note
            ) VALUES(?,?,?,?,?,?,?)""", (
                _id(), str(cheque_id), old_status, "collected_cash", now, str(actor_user_id or ""),
                "وصول نقدی چک و ثبت در صندوق فروشگاه",
            ))
        return self.get(cheque_id)

    def confirm_bank_collection(self, actor_user_id, deposit_id, settlement_date, journal_id, note=""):
        """User-confirmed bank pass: the caller posts the bank journal first; this records it once."""
        journal_id = str(journal_id or "").strip()
        if not actor_user_id:
            raise ChequeValidationError("کاربر تأییدکننده وصول بانکی مشخص نیست.")
        if not journal_id:
            raise ChequeValidationError("سند حسابداری وصول بانکی مشخص نیست.")
        normalized_date = _iso_date(settlement_date, "تاریخ واقعی وصول بانکی")
        now = _now()
        with self.database.transaction() as conn:
            deposit = conn.execute("SELECT * FROM cheque_deposits WHERE id=?", (str(deposit_id),)).fetchone()
            if not deposit:
                raise ChequeValidationError("سابقه خواباندن چک به بانک پیدا نشد.")
            if deposit["status"] != "in_clearing":
                raise ChequeValidationError("این خواباندن چک قبلاً تعیین تکلیف شده است.")
            row = conn.execute("SELECT * FROM cheques WHERE id=?", (deposit["cheque_id"],)).fetchone()
            if not row or row["status"] != "in_clearing":
                raise ChequeValidationError("وضعیت چک با سابقه در جریان وصول سازگار نیست.")
            self._assert_due_date_reached(dict(row), normalized_date)
            duplicate = conn.execute(
                "SELECT id FROM cheque_settlement_events WHERE cheque_id=?", (deposit["cheque_id"],)
            ).fetchone()
            if duplicate:
                raise ChequeValidationError("برای این چک قبلاً وصول نهایی ثبت شده است.")
            conn.execute("""UPDATE cheque_deposits SET status='collected',confirmed_date=?,confirmed_at=?,
                confirmed_by_user_id=?,accounting_journal_id=?,note=?,updated_at=? WHERE id=? AND status='in_clearing'""",
                (normalized_date, now, str(actor_user_id or ""), journal_id,
                 str(note or "").strip(), now, str(deposit_id)))
            conn.execute("""INSERT INTO cheque_settlement_events(
                id,cheque_id,settlement_type,financial_account_id,amount_minor,currency_code,
                settlement_date,settled_at,actor_user_id,accounting_journal_id,deposit_id,note
            ) VALUES(?,?,'bank',?,?,?,?,?,?,?,?,?)""", (
                _id(), str(deposit["cheque_id"]), str(deposit["bank_account_id"]),
                int(deposit["amount_minor"]), deposit["currency_code"], normalized_date,
                now, str(actor_user_id or ""), journal_id, str(deposit_id),
                str(note or "").strip(),
            ))
            conn.execute("UPDATE cheques SET status='collected',updated_at=?,updated_by_user_id=? WHERE id=?",
                         (now, str(actor_user_id or ""), str(deposit["cheque_id"])))
            conn.execute("""INSERT INTO cheque_status_events(
                id,cheque_id,from_status,to_status,event_at,actor_user_id,note
            ) VALUES(?,?,?,?,?,?,?)""", (
                _id(), str(deposit["cheque_id"]), "in_clearing", "collected", now,
                str(actor_user_id or ""), "وصول بانکی با تأیید صریح کاربر؛ افزایش موجودی حساب مقصد",
            ))
        return self.get(cheque_id=deposit["cheque_id"])

    def get_settlement_history(self, cheque_id):
        if not self.get(cheque_id):
            raise ChequeValidationError("چک موردنظر پیدا نشد.")
        rows = self.database.connection.execute(
            "SELECT * FROM cheque_settlement_events WHERE cheque_id=? ORDER BY settled_at,id",
            (str(cheque_id),),
        ).fetchall()
        return [dict(row) for row in rows]

    def record_issued_pass(self, actor_user_id, cheque_id, pass_date,
                           accounting_journal_id, bank_reference="", note=""):
        """Record the actual bank pass of an issued cheque with its posted journal.

        The payment voucher originally records a credit to cheque-payable.
        This operation debits cheque-payable and credits the selected bank
        account; no second payment voucher is created.
        """
        if not actor_user_id:
            raise ChequeValidationError("کاربر ثبت‌کننده پاس شدن چک مشخص نیست.")
        journal_id = str(accounting_journal_id or "").strip()
        if not journal_id:
            raise ChequeValidationError("سند حسابداری پاس شدن چک مشخص نیست.")
        normalized_date = _iso_date(pass_date, "تاریخ پاس شدن چک")
        bank_reference = str(bank_reference or "").strip()[:100]
        note = str(note or "").strip()
        now = _now()
        with self.database.transaction() as conn:
            row = conn.execute("SELECT * FROM cheques WHERE id=?", (str(cheque_id),)).fetchone()
            if not row:
                raise ChequeValidationError("چک موردنظر پیدا نشد.")
            self._assert_due_date_reached(dict(row), normalized_date)
            if row["direction"] != "issued":
                raise ChequeValidationError("عملیات پاس شدن فقط برای چک‌های صادرشده قابل انجام است.")
            if row["status"] != "issued":
                raise ChequeValidationError("این چک قبلاً تعیین تکلیف شده یا در وضعیت صادرشده نیست.")
            if not str(row["financial_account_id"] or "").strip():
                raise ChequeValidationError("حساب بانکی صادرکننده برای این چک مشخص نشده است.")
            if normalized_date < str(row["issue_date"]):
                raise ChequeValidationError("تاریخ پاس شدن نمی‌تواند پیش از تاریخ صدور چک باشد.")
            linked = conn.execute(
                "SELECT 1 FROM cheque_financial_events WHERE cheque_id=? AND component_type='cheque_issued' LIMIT 1",
                (str(cheque_id),),
            ).fetchone()
            if not linked:
                raise ChequeValidationError("این چک هنوز به سند پرداخت متصل نیست؛ ابتدا آن را در فرم پرداخت ثبت کنید.")
            duplicate = conn.execute(
                "SELECT id FROM cheque_issued_pass_events WHERE cheque_id=? OR accounting_journal_id=?",
                (str(cheque_id), journal_id),
            ).fetchone()
            if duplicate:
                raise ChequeValidationError("پاس شدن این چک قبلاً ثبت شده است.")
            conn.execute("""INSERT INTO cheque_issued_pass_events(
                id,cheque_id,financial_account_id,amount_minor,currency_code,pass_date,
                passed_at,actor_user_id,bank_reference,accounting_journal_id,note
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?)""", (
                _id(), str(cheque_id), str(row["financial_account_id"]),
                int(row["amount_minor"]), str(row["currency_code"]), normalized_date,
                now, str(actor_user_id), bank_reference, journal_id, note,
            ))
            conn.execute(
                "UPDATE cheques SET status='paid',updated_at=?,updated_by_user_id=? WHERE id=? AND status='issued'",
                (now, str(actor_user_id), str(cheque_id)),
            )
            event_note = "پاس شدن چک صادرشده در تاریخ {}".format(normalized_date)
            if bank_reference:
                event_note += " | شماره پیگیری بانک {}".format(bank_reference)
            if note:
                event_note += " | " + note
            conn.execute("""INSERT INTO cheque_status_events(
                id,cheque_id,from_status,to_status,event_at,actor_user_id,note
            ) VALUES(?,?,?,?,?,?,?)""", (
                _id(), str(cheque_id), "issued", "paid", now,
                str(actor_user_id), event_note,
            ))
        return self.get(cheque_id)

    def get_issued_pass_history(self, cheque_id):
        if not self.get(cheque_id):
            raise ChequeValidationError("چک موردنظر پیدا نشد.")
        rows = self.database.connection.execute(
            "SELECT * FROM cheque_issued_pass_events WHERE cheque_id=? ORDER BY passed_at,id",
            (str(cheque_id),),
        ).fetchall()
        return [dict(row) for row in rows]

    def list_due(self, as_of=None, through=None, direction=""):
        start = _iso_date(as_of or date.today().isoformat(), "تاریخ مبنا")
        end = _iso_date(through, "تاریخ پایان") if through else start
        if end < start:
            raise ChequeValidationError("پایان بازه نمی‌تواند پیش از تاریخ مبنا باشد.")
        clauses = ["due_date>=?", "due_date<=?", "status NOT IN ('collected','collected_cash','paid','returned','returned_delivered','cancelled')"]
        params = [start, end]
        if direction:
            if direction not in DIRECTIONS:
                raise ChequeValidationError("نوع چک معتبر نیست.")
            clauses.append("direction=?")
            params.append(direction)
        rows = self.database.connection.execute(
            "SELECT * FROM cheques WHERE {} ORDER BY due_date,cheque_number".format(" AND ".join(clauses)),
            params,
        ).fetchall()
        return [dict(row) for row in rows]

    def close(self):
        self.database.connection.close()
