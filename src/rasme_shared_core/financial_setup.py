"""Financial setup persistence for base currency, cashboxes and bank accounts.

All monetary values are stored as integers in the selected base currency.
Opening-balance entries and financial audit records are immutable.  The base
currency is locked after the first non-zero opening balance or a posted
financial document.
"""
import os
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal

from rasme_shared_core.iran_banks import validate_bank_name
from rasme_shared_core.persian_text import normalize_persian_display, to_standard_digits
from rasme_kasebi_persian.core.jalali import jalali_to_gregorian, format_jalali

BASE_CURRENCIES = ("IRR", "IRT")
CURRENCY_TITLES = {"IRR": "ریال", "IRT": "تومان"}
ACCOUNT_KINDS = ("cashbox", "bank")
ACCOUNT_TYPE_TITLES = ("جاری", "پس‌انداز", "کوتاه‌مدت", "بلندمدت", "قرض‌الحسنه")
MAX_AMOUNT = 9_000_000_000_000_000_000
SCHEMA_VERSION = 5


def _utc_now():
    return datetime.now(timezone.utc).isoformat()


def _digits(value):
    return to_standard_digits(str(value or "")).strip()


def _parse_amount(value):
    raw = _digits(value)
    for separator in (",", "٬", "،", " ", "\u00a0"):
        raw = raw.replace(separator, "")
    if raw == "":
        return 0
    if not raw.isdigit():
        raise FinancialSetupValidationError("مانده افتتاحیه باید فقط عدد صحیح باشد.")
    amount = int(raw)
    if amount < 0 or amount > MAX_AMOUNT:
        raise FinancialSetupValidationError("مبلغ واردشده خارج از محدوده مجاز است.")
    return amount


def _parse_jalali_date(value):
    raw = _digits(value).replace("-", "/").replace(".", "/")
    parts = raw.split("/")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        raise FinancialSetupValidationError("تاریخ باید به شکل سال/ماه/روز شمسی وارد شود.")
    try:
        year, month, day = (int(part) for part in parts)
        parsed = jalali_to_gregorian(year, month, day)
    except Exception:
        raise FinancialSetupValidationError("تاریخ شمسی واردشده معتبر نیست.")
    if parsed > date.today():
        raise FinancialSetupValidationError("تاریخ مانده افتتاحیه نمی‌تواند در آینده باشد.")
    return parsed.isoformat()


def _normalize_sheba(value):
    raw = _digits(value).upper()
    raw = re.sub(r"[\s\-]", "", raw)
    if not raw:
        return ""
    if raw.isdigit() and len(raw) == 24:
        raw = "IR" + raw
    if not re.match(r"^IR[0-9]{24}$", raw):
        raise FinancialSetupValidationError("شماره شبا باید با IR و ۲۴ رقم پس از آن وارد شود.")
    return raw


def convert_amount(amount, from_currency, to_currency):
    """Return an exact Decimal conversion using the fixed 10:1 relationship."""
    if from_currency not in BASE_CURRENCIES or to_currency not in BASE_CURRENCIES:
        raise ValueError("واحد پول پشتیبانی نمی‌شود.")
    value = Decimal(str(amount))
    if from_currency == to_currency:
        return value
    if from_currency == "IRR" and to_currency == "IRT":
        return value / Decimal("10")
    return value * Decimal("10")


def format_decimal_persian(value):
    """Format a Decimal with grouping, no unnecessary zeroes, Persian digits."""
    decimal_value = Decimal(str(value))
    text = format(decimal_value, ",f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    text = text.replace(",", "٬").replace(".", "٫")
    return normalize_persian_display(text)


class FinancialSetupValidationError(ValueError):
    """Raised when currency, account or opening balance input is invalid."""


class FinancialSetupDatabase(object):
    """SQLite database for base currency, cashboxes, bank accounts and balances."""

    def __init__(self, path):
        self.path = str(path)
        if self.path != ":memory:":
            parent = os.path.dirname(os.path.abspath(self.path))
            if parent and not os.path.isdir(parent):
                os.makedirs(parent)
        self.connection = sqlite3.connect(
            self.path, timeout=15, isolation_level=None, check_same_thread=False
        )
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys = ON")
        self.connection.execute("PRAGMA busy_timeout = 15000")
        if self.path != ":memory:":
            self.connection.execute("PRAGMA journal_mode = WAL")
        self.connection.execute("PRAGMA synchronous = FULL")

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
        now_text = now_text or _utc_now()
        with self.transaction() as conn:
            current = int(conn.execute("PRAGMA user_version").fetchone()[0])
            if current > SCHEMA_VERSION:
                raise RuntimeError("نسخه اطلاعات مالی از نسخه برنامه جدیدتر است.")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                "version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL, description TEXT NOT NULL)"
            )
            if current < 1:
                conn.execute(
                    """CREATE TABLE IF NOT EXISTS financial_settings (
                        id INTEGER PRIMARY KEY CHECK (id = 1),
                        base_currency TEXT NOT NULL CHECK (base_currency IN ('IRR','IRT')),
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        updated_by_user_id TEXT NOT NULL,
                        currency_locked_at TEXT,
                        currency_lock_reason TEXT NOT NULL DEFAULT '',
                        currency_lock_reference TEXT NOT NULL DEFAULT '',
                        setup_completed_at TEXT NOT NULL
                    )"""
                )
                conn.execute(
                    """CREATE TABLE IF NOT EXISTS financial_accounts (
                        id TEXT PRIMARY KEY,
                        account_kind TEXT NOT NULL CHECK (account_kind IN ('cashbox','bank')),
                        title TEXT NOT NULL,
                        bank_name TEXT NOT NULL DEFAULT '',
                        account_type TEXT NOT NULL DEFAULT '',
                        account_number TEXT NOT NULL DEFAULT '',
                        sheba TEXT NOT NULL DEFAULT '',
                        branch_name TEXT NOT NULL DEFAULT '',
                        cashbox_code TEXT NOT NULL DEFAULT '',
                        is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0,1)),
                        created_at TEXT NOT NULL,
                        created_by_user_id TEXT NOT NULL
                    )"""
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS ix_financial_accounts_kind_active "
                    "ON financial_accounts(account_kind,is_active,title)"
                )
                conn.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS ux_financial_bank_number "
                    "ON financial_accounts(bank_name,account_number) "
                    "WHERE account_kind='bank' AND account_number <> ''"
                )
                conn.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS ux_financial_bank_sheba "
                    "ON financial_accounts(sheba) "
                    "WHERE account_kind='bank' AND sheba <> ''"
                )
                conn.execute(
                    """CREATE TABLE IF NOT EXISTS opening_balance_entries (
                        id TEXT PRIMARY KEY,
                        account_id TEXT NOT NULL UNIQUE,
                        amount_minor INTEGER NOT NULL CHECK (amount_minor >= 0),
                        balance_date TEXT NOT NULL,
                        currency_code TEXT NOT NULL CHECK (currency_code IN ('IRR','IRT')),
                        created_at TEXT NOT NULL,
                        created_by_user_id TEXT NOT NULL,
                        FOREIGN KEY (account_id) REFERENCES financial_accounts(id) ON DELETE RESTRICT
                    )"""
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS ix_opening_balance_date ON opening_balance_entries(balance_date)"
                )
                conn.execute(
                    """CREATE TABLE IF NOT EXISTS financial_audit (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        occurred_at TEXT NOT NULL,
                        actor_user_id TEXT NOT NULL,
                        event_type TEXT NOT NULL,
                        subject_id TEXT NOT NULL DEFAULT '',
                        details TEXT NOT NULL DEFAULT ''
                    )"""
                )
                conn.execute(
                    """CREATE TRIGGER IF NOT EXISTS trg_financial_audit_no_update
                    BEFORE UPDATE ON financial_audit BEGIN
                        SELECT RAISE(ABORT, 'financial audit records are immutable');
                    END"""
                )
                conn.execute(
                    """CREATE TRIGGER IF NOT EXISTS trg_financial_audit_no_delete
                    BEFORE DELETE ON financial_audit BEGIN
                        SELECT RAISE(ABORT, 'financial audit records are immutable');
                    END"""
                )
                conn.execute(
                    """CREATE TRIGGER IF NOT EXISTS trg_opening_balance_no_update
                    BEFORE UPDATE ON opening_balance_entries BEGIN
                        SELECT RAISE(ABORT, 'opening balance entries are immutable');
                    END"""
                )
                conn.execute(
                    """CREATE TRIGGER IF NOT EXISTS trg_opening_balance_no_delete
                    BEFORE DELETE ON opening_balance_entries BEGIN
                        SELECT RAISE(ABORT, 'opening balance entries are immutable');
                    END"""
                )
                conn.execute(
                    "INSERT INTO schema_migrations(version,applied_at,description) VALUES(1,?,?)",
                    (now_text, "ایجاد تنظیمات واحد پول، صندوق‌ها، حساب‌های بانکی و مانده‌های افتتاحیه"),
                )
                conn.execute("PRAGMA user_version = 1")
                current = 1
            if current < 2:
                columns = {row[1] for row in conn.execute("PRAGMA table_info(financial_settings)").fetchall()}
                if "vat_rate_percent" not in columns:
                    conn.execute(
                        "ALTER TABLE financial_settings ADD COLUMN vat_rate_percent TEXT NOT NULL DEFAULT '10'"
                    )
                conn.execute(
                    "INSERT OR IGNORE INTO schema_migrations(version,applied_at,description) VALUES(2,?,?)",
                    (now_text, "افزودن نرخ مدیریتی مالیات بر ارزش افزوده به تنظیمات مالی"),
                )
                conn.execute("PRAGMA user_version = 2")
                current = 2
            if current < 3:
                # Preserve all existing opening-balance documents.  The reason
                # is an additive attribute with a safe legacy default; no rows
                # are rewritten and immutable-document triggers remain intact.
                columns = {row[1] for row in conn.execute(
                    "PRAGMA table_info(opening_balance_entries)"
                ).fetchall()}
                if "reason" not in columns:
                    conn.execute(
                        "ALTER TABLE opening_balance_entries "
                        "ADD COLUMN reason TEXT NOT NULL DEFAULT 'شرح اولیه ثبت نشده'"
                    )
                conn.execute(
                    "INSERT OR IGNORE INTO schema_migrations(version,applied_at,description) VALUES(3,?,?)",
                    (now_text, "افزودن علت ثبت به سوابق تغییرناپذیر مانده افتتاحیه صندوق و بانک"),
                )
                conn.execute("PRAGMA user_version = 3")
                current = 3
            if current < 4:
                # A separate append-only history stores supplementary notes for
                # legacy opening balances without changing their source rows.
                conn.execute(
                    """CREATE TABLE IF NOT EXISTS opening_balance_reason_notes (
                        id TEXT PRIMARY KEY,
                        opening_balance_entry_id TEXT NOT NULL,
                        reason TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        created_by_user_id TEXT NOT NULL,
                        FOREIGN KEY (opening_balance_entry_id)
                            REFERENCES opening_balance_entries(id) ON DELETE RESTRICT
                    )"""
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS ix_opening_balance_reason_notes_entry "
                    "ON opening_balance_reason_notes(opening_balance_entry_id,created_at)"
                )
                conn.execute(
                    """CREATE TRIGGER IF NOT EXISTS trg_opening_balance_reason_notes_no_update
                    BEFORE UPDATE ON opening_balance_reason_notes BEGIN
                        SELECT RAISE(ABORT, 'opening balance reason notes are immutable');
                    END"""
                )
                conn.execute(
                    """CREATE TRIGGER IF NOT EXISTS trg_opening_balance_reason_notes_no_delete
                    BEFORE DELETE ON opening_balance_reason_notes BEGIN
                        SELECT RAISE(ABORT, 'opening balance reason notes are immutable');
                    END"""
                )
                # Backfill one historical note per legacy opening-balance row.
                # Deterministic IDs make this safe if a prior partial migration
                # created some notes before its version marker was committed.
                rows = conn.execute(
                    "SELECT id,reason,created_at,created_by_user_id "
                    "FROM opening_balance_entries ORDER BY created_at,id"
                ).fetchall()
                for row in rows:
                    note_id = "legacy-opening-reason-" + str(row["id"])
                    conn.execute(
                        """INSERT OR IGNORE INTO opening_balance_reason_notes(
                            id,opening_balance_entry_id,reason,created_at,created_by_user_id
                        ) VALUES(?,?,?,?,?)""",
                        (note_id, row["id"], row["reason"], row["created_at"], row["created_by_user_id"]),
                    )
                conn.execute(
                    "INSERT OR IGNORE INTO schema_migrations(version,applied_at,description) VALUES(4,?,?)",
                    (now_text, "افزودن سابقهٔ توضیح تکمیلی برای مانده‌های افتتاحیهٔ قدیمی بدون تغییر اسناد اصلی"),
                )
                conn.execute("PRAGMA user_version = 4")
                current = 4
            if current < 5:
                # Global VAT availability is an additive preference.  Existing
                # invoices, returns and ledger balances are deliberately not
                # touched; legacy installations default to enabled to preserve
                # their current behavior until the manager changes the switch.
                existing_tables = {row[0] for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()}
                # Some legacy finance-only databases have account/opening
                # tables but have never initialized global settings. Do not
                # synthesize settings or rewrite balances in that case.
                if "financial_settings" in existing_tables:
                    columns = {row[1] for row in conn.execute(
                        "PRAGMA table_info(financial_settings)"
                    ).fetchall()}
                    if "vat_enabled" not in columns:
                        conn.execute(
                            "ALTER TABLE financial_settings ADD COLUMN vat_enabled INTEGER NOT NULL DEFAULT 1 "
                            "CHECK (vat_enabled IN (0,1))"
                        )
                conn.execute(
                    "INSERT OR IGNORE INTO schema_migrations(version,applied_at,description) VALUES(5,?,?)",
                    (now_text, "افزودن کلید سراسری فعال‌سازی مالیات بر ارزش افزوده بدون تغییر اسناد و مانده‌های تاریخی"),
                )
                conn.execute("PRAGMA user_version = 5")

    def close(self):
        self.connection.close()


class FinancialSetupService(object):
    """Business rules and persistence for the Stage 4 financial setup."""

    def __init__(self, database):
        self.database = database

    def get_settings(self):
        row = self.database.connection.execute(
            "SELECT * FROM financial_settings WHERE id=1"
        ).fetchone()
        return dict(row) if row else None

    def get_vat_rate(self):
        """Return the configured rate; legacy/incomplete finance DBs default to 10%."""
        try:
            settings = self.get_settings() or {}
        except sqlite3.OperationalError:
            # Some legacy finance-only profiles have no settings row/table yet.
            # Preserve the former default behavior until initial setup completes.
            return "10"
        return str(settings.get("vat_rate_percent") or "10")

    def get_vat_enabled(self):
        """Return the global switch; legacy/incomplete profiles remain enabled."""
        try:
            settings = self.get_settings() or {}
        except sqlite3.OperationalError:
            return True
        return bool(int(settings.get("vat_enabled", 1) or 0))

    def get_effective_vat_rate(self):
        """Rate used for new operations; retain configured rate while globally disabled."""
        return self.get_vat_rate() if self.get_vat_enabled() else "0"

    def set_vat_enabled(self, enabled, actor_user_id):
        """Persist the global VAT switch without revising any historical document."""
        if not actor_user_id:
            raise FinancialSetupValidationError("کاربر ثبت‌کننده مشخص نیست.")
        value = 1 if bool(enabled) else 0
        now = _utc_now()
        with self.database.transaction() as conn:
            existing = conn.execute("SELECT id,vat_enabled FROM financial_settings WHERE id=1").fetchone()
            if not existing:
                raise FinancialSetupValidationError("ابتدا تنظیمات مالی اولیه را تکمیل کنید.")
            previous = int(existing["vat_enabled"] or 0)
            if previous == value:
                return bool(value)
            conn.execute(
                "UPDATE financial_settings SET vat_enabled=?,updated_at=?,updated_by_user_id=? WHERE id=1",
                (value, now, str(actor_user_id)),
            )
            conn.execute(
                "INSERT INTO financial_audit(occurred_at,actor_user_id,event_type,subject_id,details) VALUES(?,?,?,?,?)",
                (now, str(actor_user_id), "financial.vat_enabled.changed", "vat_enabled", str(value)),
            )
        return bool(value)

    def set_vat_settings(self, rate_percent, enabled, actor_user_id):
        """Atomically save VAT rate and global switch; never rewrite documents."""
        raw = _digits(rate_percent).replace("٬", "").replace("٫", ".").replace(",", ".")
        try:
            rate = Decimal(raw)
        except Exception:
            raise FinancialSetupValidationError("نرخ مالیات بر ارزش افزوده معتبر نیست.")
        if not rate.is_finite() or rate < 0 or rate > Decimal("100"):
            raise FinancialSetupValidationError("نرخ مالیات بر ارزش افزوده باید بین صفر تا صد درصد باشد.")
        if not actor_user_id:
            raise FinancialSetupValidationError("کاربر ثبت‌کننده مشخص نیست.")
        rate_text = format(rate.normalize(), "f")
        value = 1 if bool(enabled) else 0
        now = _utc_now()
        with self.database.transaction() as conn:
            existing = conn.execute(
                "SELECT id,vat_rate_percent,vat_enabled FROM financial_settings WHERE id=1"
            ).fetchone()
            if not existing:
                raise FinancialSetupValidationError("ابتدا تنظیمات مالی اولیه را تکمیل کنید.")
            previous_rate = str(existing["vat_rate_percent"] or "10")
            previous_enabled = int(existing["vat_enabled"] or 0)
            if previous_rate != rate_text or previous_enabled != value:
                conn.execute(
                    "UPDATE financial_settings SET vat_rate_percent=?,vat_enabled=?,updated_at=?,updated_by_user_id=? WHERE id=1",
                    (rate_text, value, now, str(actor_user_id)),
                )
                if previous_rate != rate_text:
                    conn.execute(
                        "INSERT INTO financial_audit(occurred_at,actor_user_id,event_type,subject_id,details) VALUES(?,?,?,?,?)",
                        (now, str(actor_user_id), "financial.vat_rate.changed", "vat_rate_percent", rate_text),
                    )
                if previous_enabled != value:
                    conn.execute(
                        "INSERT INTO financial_audit(occurred_at,actor_user_id,event_type,subject_id,details) VALUES(?,?,?,?,?)",
                        (now, str(actor_user_id), "financial.vat_enabled.changed", "vat_enabled", str(value)),
                    )
        return {"rate_percent": rate_text, "enabled": bool(value)}

    def set_vat_rate(self, rate_percent, actor_user_id):
        """Persist the VAT rate; documents keep their own immutable snapshots."""
        raw = _digits(rate_percent).replace("٬", "").replace("٫", ".").replace(",", ".")
        try:
            rate = Decimal(raw)
        except Exception:
            raise FinancialSetupValidationError("نرخ مالیات بر ارزش افزوده معتبر نیست.")
        if not rate.is_finite() or rate < 0 or rate > Decimal("100"):
            raise FinancialSetupValidationError("نرخ مالیات بر ارزش افزوده باید بین صفر تا صد درصد باشد.")
        rate_text = format(rate.normalize(), "f")
        if not actor_user_id:
            raise FinancialSetupValidationError("کاربر ثبت‌کننده مشخص نیست.")
        now = _utc_now()
        with self.database.transaction() as conn:
            existing = conn.execute("SELECT id FROM financial_settings WHERE id=1").fetchone()
            if not existing:
                raise FinancialSetupValidationError("ابتدا تنظیمات مالی اولیه را تکمیل کنید.")
            conn.execute(
                "UPDATE financial_settings SET vat_rate_percent=?,updated_at=?,updated_by_user_id=? WHERE id=1",
                (rate_text, now, str(actor_user_id)),
            )
            conn.execute(
                "INSERT INTO financial_audit(occurred_at,actor_user_id,event_type,subject_id,details) VALUES(?,?,?,?,?)",
                (now, str(actor_user_id), "financial.vat_rate.changed", "vat_rate_percent", rate_text),
            )
        return rate_text

    def is_setup_complete(self):
        settings = self.get_settings()
        if settings is None:
            return False
        count = self.database.connection.execute(
            "SELECT COUNT(*) FROM financial_accounts WHERE is_active=1"
        ).fetchone()[0]
        return count > 0

    def currency_is_locked(self):
        settings = self.get_settings()
        return bool(settings and settings.get("currency_locked_at"))

    def get_accounts(self, active_only=True):
        where = "WHERE a.is_active=1" if active_only else ""
        rows = self.database.connection.execute(
            """SELECT a.*, o.amount_minor AS opening_amount,
                      o.balance_date AS opening_date, o.currency_code AS opening_currency
               FROM financial_accounts a
               LEFT JOIN opening_balance_entries o ON o.account_id=a.id
               {} ORDER BY CASE a.account_kind WHEN 'cashbox' THEN 0 ELSE 1 END,
                        a.created_at, a.rowid""".format(where)
        ).fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def _validate_account(payload):
        data = dict(payload or {})
        kind = str(data.get("account_kind") or "").strip()
        if kind not in ACCOUNT_KINDS:
            raise FinancialSetupValidationError("نوع حساب معتبر نیست.")
        title = normalize_persian_display(data.get("title", ""), convert_digits=False).strip()
        if not title or len(title) > 100:
            raise FinancialSetupValidationError("عنوان صندوق یا حساب بانکی را وارد کنید.")
        amount = _parse_amount(data.get("opening_amount", "0"))
        balance_date = _parse_jalali_date(data.get("opening_date", ""))
        result = {
            "account_kind": kind,
            "title": title,
            "opening_amount": amount,
            "opening_date": balance_date,
            "bank_name": "",
            "account_type": "",
            "account_number": "",
            "sheba": "",
            "branch_name": "",
            "cashbox_code": "",
        }
        if kind == "cashbox":
            result["cashbox_code"] = normalize_persian_display(
                data.get("cashbox_code", ""), convert_digits=True
            ).strip()
            if len(result["cashbox_code"]) > 30:
                raise FinancialSetupValidationError("کد صندوق بیش از حد طولانی است.")
        else:
            bank_name = normalize_persian_display(data.get("bank_name", ""), convert_digits=False).strip()
            try:
                result["bank_name"] = validate_bank_name(bank_name)
            except ValueError as exc:
                raise FinancialSetupValidationError(str(exc))
            account_type = str(data.get("account_type") or "").strip()
            if account_type not in ACCOUNT_TYPE_TITLES:
                raise FinancialSetupValidationError("نوع حساب بانکی را انتخاب کنید.")
            account_number = _digits(data.get("account_number", ""))
            account_number = re.sub(r"[\s\-]", "", account_number)
            if account_number and not account_number.isdigit():
                raise FinancialSetupValidationError("شماره حساب بانکی باید فقط شامل رقم باشد.")
            sheba = _normalize_sheba(data.get("sheba", ""))
            if not account_number and not sheba:
                raise FinancialSetupValidationError("شماره حساب یا شماره شبا را وارد کنید.")
            branch_name = normalize_persian_display(
                data.get("branch_name", ""), convert_digits=False
            ).strip()
            if len(branch_name) > 100:
                raise FinancialSetupValidationError("نام شعبه بیش از حد طولانی است.")
            result.update({
                "account_type": account_type,
                "account_number": account_number,
                "sheba": sheba,
                "branch_name": branch_name,
            })
        return result

    def save_configuration(self, base_currency, accounts, actor_user_id):
        """Create the initial configuration or append additional accounts.

        Opening balances are immutable after being created. To correct a
        balance after launch, a later adjustment document must be used.
        """
        if base_currency not in BASE_CURRENCIES:
            raise FinancialSetupValidationError("واحد پول پایه را انتخاب کنید.")
        if not actor_user_id:
            raise FinancialSetupValidationError("شناسه کاربر ثبت‌کننده مشخص نیست.")
        normalized = [self._validate_account(item) for item in (accounts or [])]
        settings = self.get_settings()
        complete = self.is_setup_complete()
        if not complete and not any(item.get("account_kind") == "cashbox" for item in normalized):
            # Every first-run installation starts with a usable physical cashbox.
            # The user may still add other cashboxes/banks now or later.
            normalized.append(self._validate_account({
                "account_kind": "cashbox",
                "title": "صندوق نقدی فروشگاه",
                "opening_amount": 0,
                "opening_date": format_jalali(date.today()),
            }))
        if settings and settings.get("currency_locked_at") and base_currency != settings[
                "base_currency"]:
            raise FinancialSetupValidationError(
                "پس از ثبت نخستین مانده افتتاحیه یا سند مالی، تغییر واحد پول پایه مجاز نیست."
            )

        now = _utc_now()
        created_accounts = []
        try:
            with self.database.transaction() as conn:
                row = conn.execute("SELECT * FROM financial_settings WHERE id=1").fetchone()
                if row is None:
                    conn.execute(
                        """INSERT INTO financial_settings(
                            id,base_currency,created_at,updated_at,updated_by_user_id,
                            currency_locked_at,currency_lock_reason,currency_lock_reference,
                            setup_completed_at
                        ) VALUES(1,?,?,?, ?,NULL,'','',?)""",
                        (base_currency, now, now, str(actor_user_id), now),
                    )
                    old_currency = ""
                else:
                    old_currency = row["base_currency"]
                    if row["currency_locked_at"] and base_currency != old_currency:
                        raise FinancialSetupValidationError(
                            "واحد پول پایه پس از ثبت نخستین سند مالی قفل شده است."
                        )
                    if base_currency != old_currency:
                        conn.execute(
                            "UPDATE financial_settings SET base_currency=?,updated_at=?,updated_by_user_id=? WHERE id=1",
                            (base_currency, now, str(actor_user_id)),
                        )
                if old_currency != base_currency:
                    conn.execute(
                        "INSERT INTO financial_audit(occurred_at,actor_user_id,event_type,subject_id,details) "
                        "VALUES(?,?,?,?,?)",
                        (now, str(actor_user_id), "financial.base_currency.changed", "base_currency", base_currency),
                    )

                for item in normalized:
                    if item["account_kind"] == "cashbox":
                        duplicate = conn.execute(
                            "SELECT id FROM financial_accounts WHERE account_kind='cashbox' AND title=? AND is_active=1",
                            (item["title"],),
                        ).fetchone()
                        if duplicate:
                            raise FinancialSetupValidationError("صندوقی با این نام قبلاً ثبت شده است.")
                    else:
                        if item["account_number"]:
                            duplicate = conn.execute(
                                "SELECT id FROM financial_accounts WHERE account_kind='bank' AND bank_name=? AND account_number=?",
                                (item["bank_name"], item["account_number"]),
                            ).fetchone()
                            if duplicate:
                                raise FinancialSetupValidationError("این شماره حساب برای همین بانک قبلاً ثبت شده است.")
                        if item["sheba"]:
                            duplicate = conn.execute(
                                "SELECT id FROM financial_accounts WHERE account_kind='bank' AND sheba=?",
                                (item["sheba"],),
                            ).fetchone()
                            if duplicate:
                                raise FinancialSetupValidationError("این شماره شبا قبلاً ثبت شده است.")

                    account_id = str(uuid.uuid4())
                    conn.execute(
                        """INSERT INTO financial_accounts(
                            id,account_kind,title,bank_name,account_type,account_number,
                            sheba,branch_name,cashbox_code,is_active,created_at,created_by_user_id
                        ) VALUES(?,?,?,?,?,?,?,?,?,1,?,?)""",
                        (
                            account_id, item["account_kind"], item["title"], item["bank_name"],
                            item["account_type"], item["account_number"], item["sheba"],
                            item["branch_name"], item["cashbox_code"], now, str(actor_user_id),
                        ),
                    )
                    opening_id = str(uuid.uuid4())
                    conn.execute(
                        """INSERT INTO opening_balance_entries(
                            id,account_id,amount_minor,balance_date,currency_code,created_at,created_by_user_id
                        ) VALUES(?,?,?,?,?,?,?)""",
                        (
                            opening_id, account_id, item["opening_amount"], item["opening_date"],
                            base_currency, now, str(actor_user_id),
                        ),
                    )
                    conn.execute(
                        "INSERT INTO financial_audit(occurred_at,actor_user_id,event_type,subject_id,details) "
                        "VALUES(?,?,?,?,?)",
                        (
                            now, str(actor_user_id), "financial.account.created", account_id,
                            "{}|{}|{}".format(item["account_kind"], item["title"], item["opening_amount"]),
                        ),
                    )
                    created_accounts.append(account_id)
                    if item["opening_amount"] > 0:
                        current_lock = conn.execute(
                            "SELECT currency_locked_at FROM financial_settings WHERE id=1"
                        ).fetchone()[0]
                        if not current_lock:
                            conn.execute(
                                """UPDATE financial_settings SET currency_locked_at=?,
                                   currency_lock_reason=?,currency_lock_reference=?,updated_at=?,updated_by_user_id=?
                                   WHERE id=1""",
                                (now, "ثبت مانده افتتاحیه", opening_id, now, str(actor_user_id)),
                            )
                            conn.execute(
                                "INSERT INTO financial_audit(occurred_at,actor_user_id,event_type,subject_id,details) "
                                "VALUES(?,?,?,?,?)",
                                (now, str(actor_user_id), "financial.base_currency.locked", opening_id,
                                 "ثبت نخستین مانده افتتاحیه"),
                            )
        except sqlite3.IntegrityError as exc:
            message = str(exc)
            if "financial_accounts.bank_name" in message or "ux_financial_bank_number" in message:
                raise FinancialSetupValidationError("این شماره حساب بانکی قبلاً ثبت شده است.")
            if "financial_accounts.sheba" in message or "ux_financial_bank_sheba" in message:
                raise FinancialSetupValidationError("این شماره شبا قبلاً ثبت شده است.")
            raise FinancialSetupValidationError("ثبت اطلاعات مالی انجام نشد؛ موارد تکراری را بررسی کنید.")
        return self.get_configuration()

    def lock_base_currency_for_document(self, document_id, document_type, actor_user_id):
        """Lock base currency when a future financial document is posted."""
        if not document_id or not document_type or not actor_user_id:
            raise ValueError("مشخصات سند مالی برای قفل واحد پول کامل نیست.")
        now = _utc_now()
        with self.database.transaction() as conn:
            settings = conn.execute("SELECT * FROM financial_settings WHERE id=1").fetchone()
            if settings is None:
                raise FinancialSetupValidationError("تنظیمات مالی اولیه هنوز ثبت نشده است.")
            if not settings["currency_locked_at"]:
                conn.execute(
                    """UPDATE financial_settings SET currency_locked_at=?,currency_lock_reason=?,
                       currency_lock_reference=?,updated_at=?,updated_by_user_id=? WHERE id=1""",
                    (now, "قطعی‌سازی نخستین سند مالی", str(document_id), now, str(actor_user_id)),
                )
                conn.execute(
                    "INSERT INTO financial_audit(occurred_at,actor_user_id,event_type,subject_id,details) "
                    "VALUES(?,?,?,?,?)",
                    (now, str(actor_user_id), "financial.base_currency.locked", str(document_id),
                     "{}: {}".format(str(document_type), str(document_id))),
                )
        return self.get_settings()

    def get_configuration(self):
        settings = self.get_settings()
        if settings is None:
            return None
        return {
            "settings": settings,
            "accounts": self.get_accounts(active_only=False),
            "is_complete": self.is_setup_complete(),
        }

    def audit_entries(self):
        rows = self.database.connection.execute(
            "SELECT * FROM financial_audit ORDER BY id"
        ).fetchall()
        return [dict(row) for row in rows]
