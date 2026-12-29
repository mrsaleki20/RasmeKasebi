"""Persistent business identity/profile store for Rasme Kasebi.

This database is deliberately separate from identity.sqlite3. User credentials
and recovery data are never stored in the business profile database.
"""
import json
import os
import re
import shutil
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from rasme_shared_core.persian_text import normalize_persian_display, to_standard_digits

SCHEMA_VERSION = 1
TAXPAYER_TYPES = ("حقیقی", "حقوقی")

def normalize_digits(value):
    """Convert displayed Persian numerals to an internal calculation form."""
    return to_standard_digits(value)


def _utc_now():
    return datetime.now(timezone.utc).isoformat()


class BusinessProfileValidationError(ValueError):
    """Raised when a business profile does not pass input validation."""


class BusinessProfileDatabase(object):
    """Single-business SQLite database with versioned schema and audit log."""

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
                raise RuntimeError("نسخه دیتابیس اطلاعات بنگاه از نسخه برنامه جدیدتر است.")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                "version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL, description TEXT NOT NULL)"
            )
            if current < 1:
                conn.execute(
                    """CREATE TABLE IF NOT EXISTS business_profile (
                        id INTEGER PRIMARY KEY CHECK (id = 1),
                        business_name TEXT NOT NULL,
                        taxpayer_type TEXT NOT NULL CHECK (taxpayer_type IN ('حقیقی', 'حقوقی')),
                        legal_name TEXT NOT NULL,
                        national_or_company_id TEXT NOT NULL,
                        registration_number TEXT NOT NULL DEFAULT '',
                        economic_code TEXT NOT NULL,
                        business_activity TEXT NOT NULL DEFAULT '',
                        phone_primary TEXT NOT NULL,
                        phone_secondary TEXT NOT NULL DEFAULT '',
                        mobile TEXT NOT NULL DEFAULT '',
                        email TEXT NOT NULL DEFAULT '',
                        website TEXT NOT NULL DEFAULT '',
                        province TEXT NOT NULL DEFAULT '',
                        city TEXT NOT NULL,
                        postal_code TEXT NOT NULL DEFAULT '',
                        address TEXT NOT NULL,
                        notes TEXT NOT NULL DEFAULT '',
                        logo_relative_path TEXT,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        updated_by_user_id TEXT NOT NULL
                    )"""
                )
                conn.execute(
                    """CREATE TABLE IF NOT EXISTS business_profile_audit (
                        id TEXT PRIMARY KEY,
                        occurred_at TEXT NOT NULL,
                        actor_user_id TEXT NOT NULL,
                        event_type TEXT NOT NULL,
                        changed_fields_json TEXT NOT NULL
                    )"""
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS ix_business_profile_audit_time "
                    "ON business_profile_audit(occurred_at)"
                )
                conn.execute(
                    """CREATE TRIGGER IF NOT EXISTS trg_business_profile_audit_no_update
                    BEFORE UPDATE ON business_profile_audit BEGIN
                        SELECT RAISE(ABORT, 'business profile audit records are immutable');
                    END"""
                )
                conn.execute(
                    """CREATE TRIGGER IF NOT EXISTS trg_business_profile_audit_no_delete
                    BEFORE DELETE ON business_profile_audit BEGIN
                        SELECT RAISE(ABORT, 'business profile audit records are immutable');
                    END"""
                )
                conn.execute(
                    "INSERT INTO schema_migrations(version, applied_at, description) VALUES(1, ?, ?)",
                    (now_text, "ایجاد پرونده کسب‌وکار، نشانی، اطلاعات مالیاتی و سابقه تغییرات"),
                )
                conn.execute("PRAGMA user_version = 1")

    def close(self):
        self.connection.close()


class BusinessProfileService(object):
    """Validates and stores the single legal/business profile."""

    def __init__(self, database, data_directory=None):
        self.database = database
        if data_directory:
            self.data_directory = Path(data_directory)
        elif database.path == ":memory:":
            self.data_directory = Path.cwd() / "rasme_test_data"
        else:
            self.data_directory = Path(database.path).resolve().parent
        self.asset_directory = self.data_directory / "assets"

    def get_profile(self):
        row = self.database.connection.execute(
            "SELECT * FROM business_profile WHERE id = 1"
        ).fetchone()
        if row is None:
            return None
        result = dict(row)
        relative_logo = result.get("logo_relative_path")
        result["logo_path"] = (
            str(self.data_directory / relative_logo) if relative_logo else ""
        )
        return result

    @staticmethod
    def validate(payload):
        data = dict(payload or {})
        text_fields = (
            "business_name", "legal_name", "national_or_company_id", "registration_number",
            "economic_code", "business_activity", "phone_primary", "phone_secondary",
            "mobile", "email", "website", "province", "city", "postal_code", "address", "notes",
        )
        for name in text_fields:
            data[name] = str(data.get(name) or "").strip()
            if name not in ("email", "website"):
                data[name] = normalize_persian_display(data[name])

        if len(data["business_name"]) < 2 or len(data["business_name"]) > 150:
            raise BusinessProfileValidationError("نام تجاری باید بین ۲ تا ۱۵۰ نویسه باشد.")
        if data.get("taxpayer_type") not in TAXPAYER_TYPES:
            raise BusinessProfileValidationError("نوع مؤدی را مشخص کنید.")
        if not data["legal_name"]:
            if data["taxpayer_type"] == "حقیقی":
                raise BusinessProfileValidationError("نام و نام خانوادگی مؤدی را وارد کنید.")
            raise BusinessProfileValidationError("نام رسمی ثبت‌شده شخص حقوقی را وارد کنید.")
        if len(data["legal_name"]) > 200:
            raise BusinessProfileValidationError("نام رسمی یا نام مؤدی بیش از حد طولانی است.")

        identity = normalize_digits(data["national_or_company_id"])
        if not identity.isdigit():
            raise BusinessProfileValidationError("کد ملی یا شناسه ملی باید فقط شامل رقم باشد.")
        expected_length = 10 if data["taxpayer_type"] == "حقیقی" else 11
        if len(identity) != expected_length:
            label = "کد ملی ۱۰ رقمی" if data["taxpayer_type"] == "حقیقی" else "شناسه ملی ۱۱ رقمی"
            raise BusinessProfileValidationError("{} را دقیقاً وارد کنید.".format(label))
        data["national_or_company_id"] = identity

        economic_code = normalize_digits(data["economic_code"])
        if not economic_code.isdigit() or not 5 <= len(economic_code) <= 20:
            raise BusinessProfileValidationError("کد اقتصادی باید فقط شامل رقم و بین ۵ تا ۲۰ رقم باشد.")
        data["economic_code"] = economic_code

        registration = normalize_digits(data["registration_number"])
        if data["taxpayer_type"] == "حقوقی" and not registration:
            raise BusinessProfileValidationError("شماره ثبت شخص حقوقی را وارد کنید.")
        if registration and not registration.isdigit():
            raise BusinessProfileValidationError("شماره ثبت باید فقط شامل رقم باشد.")
        data["registration_number"] = registration

        def normalize_phone(field, required=False):
            raw = normalize_digits(data[field])
            digits = re.sub(r"[^0-9]", "", raw)
            if required and not digits:
                raise BusinessProfileValidationError("تلفن اصلی بنگاه را وارد کنید.")
            if digits and not 7 <= len(digits) <= 15:
                raise BusinessProfileValidationError("شماره تلفن باید بین ۷ تا ۱۵ رقم باشد.")
            data[field] = digits

        normalize_phone("phone_primary", required=True)
        normalize_phone("phone_secondary")
        normalize_phone("mobile")

        if data["email"] and not re.match(r"^[^\s@]+@[^\s@]+\.[^\s@]+$", data["email"]):
            raise BusinessProfileValidationError("قالب نشانی ایمیل معتبر نیست.")
        if not data["city"]:
            raise BusinessProfileValidationError("شهر را وارد کنید.")
        if not data["address"]:
            raise BusinessProfileValidationError("نشانی کامل بنگاه را وارد کنید.")
        postal = normalize_digits(data["postal_code"])
        if postal and (not postal.isdigit() or len(postal) != 10):
            raise BusinessProfileValidationError("کد پستی باید ۱۰ رقم باشد.")
        data["postal_code"] = postal
        if len(data["website"]) > 200:
            raise BusinessProfileValidationError("نشانی وب‌سایت بیش از حد طولانی است.")
        if len(data["address"]) > 1000:
            raise BusinessProfileValidationError("نشانی کامل بیش از حد طولانی است.")
        return data

    def save_profile(self, payload, actor_user_id, logo_source=None, remove_logo=False):
        if not actor_user_id:
            raise ValueError("شناسه کاربر ثبت‌کننده مشخص نیست.")
        data = self.validate(payload)
        if logo_source:
            source = Path(logo_source)
            if source.suffix.lower() != ".png":
                raise BusinessProfileValidationError("لوگوی اختصاصی باید با فرمت PNG باشد.")
            if not source.is_file():
                raise BusinessProfileValidationError("فایل لوگو پیدا نشد.")
            if source.stat().st_size > 5 * 1024 * 1024:
                raise BusinessProfileValidationError("حجم لوگو نباید بیشتر از ۵ مگابایت باشد.")

        now = _utc_now()
        old = self.get_profile()
        old_fields = old or {}
        self.asset_directory.mkdir(parents=True, exist_ok=True)
        logo_relative = old_fields.get("logo_relative_path")
        logo_target = self.asset_directory / "business_logo.png"
        if logo_source:
            temp_target = self.asset_directory / "business_logo.pending.png"
            shutil.copyfile(str(logo_source), str(temp_target))
            os.replace(str(temp_target), str(logo_target))
            logo_relative = "assets/business_logo.png"
        elif remove_logo:
            logo_relative = None

        changed = [
            key for key, value in data.items()
            if old_fields.get(key, "") != value
        ]
        if old_fields.get("logo_relative_path") != logo_relative:
            changed.append("logo_relative_path")
        event_type = "business_profile.created" if old is None else "business_profile.updated"
        created_at = old_fields.get("created_at") or now
        values = (
            data["business_name"], data["taxpayer_type"], data["legal_name"],
            data["national_or_company_id"], data["registration_number"], data["economic_code"],
            data["business_activity"], data["phone_primary"], data["phone_secondary"],
            data["mobile"], data["email"], data["website"], data["province"], data["city"],
            data["postal_code"], data["address"], data["notes"], logo_relative,
            created_at, now, str(actor_user_id),
        )
        with self.database.transaction() as conn:
            if old is None:
                conn.execute(
                    """INSERT INTO business_profile (
                        id,business_name,taxpayer_type,legal_name,national_or_company_id,
                        registration_number,economic_code,business_activity,phone_primary,
                        phone_secondary,mobile,email,website,province,city,postal_code,address,
                        notes,logo_relative_path,created_at,updated_at,updated_by_user_id
                    ) VALUES (1,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    values,
                )
            else:
                conn.execute(
                    """UPDATE business_profile SET
                        business_name=?,taxpayer_type=?,legal_name=?,national_or_company_id=?,
                        registration_number=?,economic_code=?,business_activity=?,phone_primary=?,
                        phone_secondary=?,mobile=?,email=?,website=?,province=?,city=?,postal_code=?,
                        address=?,notes=?,logo_relative_path=?,created_at=?,updated_at=?,updated_by_user_id=?
                        WHERE id=1""",
                    values,
                )
            conn.execute(
                "INSERT INTO business_profile_audit(id,occurred_at,actor_user_id,event_type,changed_fields_json) "
                "VALUES(?,?,?,?,?)",
                (str(uuid.uuid4()), now, str(actor_user_id), event_type, json.dumps(changed, ensure_ascii=False)),
            )
        if remove_logo and not logo_source:
            try:
                logo_target.unlink()
            except OSError:
                pass
        return self.get_profile()

    def audit_entries(self):
        return [dict(row) for row in self.database.connection.execute(
            "SELECT * FROM business_profile_audit ORDER BY occurred_at, rowid"
        ).fetchall()]
