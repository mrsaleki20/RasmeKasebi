"""Persistent party and counterparty registry for Rasme Kasebi.

One party record can hold multiple business roles (customer, supplier, cargo owner).
Records are never physically deleted; deactivation preserves references and audit history.
"""
import json
import os
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

from .persian_text import normalize_persian_display, search_matches, to_standard_digits

SCHEMA_VERSION = 6
PARTY_TYPES = ("حقیقی", "حقوقی")
PARTY_ROLES = {
    "customer": "مشتری",
    "supplier": "تأمین‌کننده",
    "cargo_owner": "صاحب بار",
    "broker": "واسطه‌گر",
}


def _now_text():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _digits(value):
    return to_standard_digits(str(value or "")).strip()


class PartyValidationError(ValueError):
    """Raised when party data is incomplete or inconsistent."""


class PartyDatabase(object):
    """SQLite data store for parties, role links and immutable change history."""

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
        self.connection.create_function(
            "rasme_search_matches", -1,
            lambda query, *values: 1 if search_matches(query, *values) else 0,
        )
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
        now_text = now_text or _now_text()
        with self.transaction() as conn:
            current = int(conn.execute("PRAGMA user_version").fetchone()[0])
            if current > SCHEMA_VERSION:
                raise RuntimeError("نسخهٔ پروندهٔ اشخاص از نسخهٔ برنامه جدیدتر است.")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                "version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL, description TEXT NOT NULL)"
            )
            if current < 1:
                conn.execute(
                    """CREATE TABLE IF NOT EXISTS parties (
                        id TEXT PRIMARY KEY,
                        party_number INTEGER NOT NULL UNIQUE,
                        party_type TEXT NOT NULL CHECK (party_type IN ('حقیقی','حقوقی')),
                        display_name TEXT NOT NULL,
                        custom_code TEXT NOT NULL DEFAULT '',
                        national_or_company_id TEXT NOT NULL DEFAULT '',
                        economic_code TEXT NOT NULL DEFAULT '',
                        registration_number TEXT NOT NULL DEFAULT '',
                        phone_primary TEXT NOT NULL DEFAULT '',
                        phone_secondary TEXT NOT NULL DEFAULT '',
                        mobile TEXT NOT NULL DEFAULT '',
                        email TEXT NOT NULL DEFAULT '',
                        province TEXT NOT NULL DEFAULT '',
                        city TEXT NOT NULL DEFAULT '',
                        postal_code TEXT NOT NULL DEFAULT '',
                        address TEXT NOT NULL DEFAULT '',
                        notes TEXT NOT NULL DEFAULT '',
                        mobile_verified_at TEXT NOT NULL DEFAULT '',
                        is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0,1)),
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        created_by_user_id TEXT NOT NULL,
                        updated_by_user_id TEXT NOT NULL
                    )"""
                )
                conn.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS ux_parties_identity "
                    "ON parties(national_or_company_id) WHERE national_or_company_id <> ''"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS ix_parties_active_name ON parties(is_active, display_name)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS ix_parties_type ON parties(party_type, is_active)"
                )
                conn.execute(
                    """CREATE TABLE IF NOT EXISTS party_roles (
                        party_id TEXT NOT NULL,
                        role_code TEXT NOT NULL CHECK (role_code IN ('customer','supplier','cargo_owner')),
                        assigned_at TEXT NOT NULL,
                        assigned_by_user_id TEXT NOT NULL,
                        PRIMARY KEY (party_id, role_code),
                        FOREIGN KEY (party_id) REFERENCES parties(id) ON DELETE RESTRICT
                    )"""
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS ix_party_roles_role ON party_roles(role_code, party_id)"
                )
                conn.execute(
                    """CREATE TABLE IF NOT EXISTS party_audit (
                        id TEXT PRIMARY KEY,
                        party_id TEXT NOT NULL,
                        occurred_at TEXT NOT NULL,
                        actor_user_id TEXT NOT NULL,
                        event_type TEXT NOT NULL,
                        changed_fields_json TEXT NOT NULL DEFAULT '[]',
                        FOREIGN KEY (party_id) REFERENCES parties(id) ON DELETE RESTRICT
                    )"""
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS ix_party_audit_party_time ON party_audit(party_id, occurred_at, id)"
                )
                conn.execute(
                    """CREATE TRIGGER IF NOT EXISTS trg_party_audit_no_update
                    BEFORE UPDATE ON party_audit BEGIN
                        SELECT RAISE(ABORT, 'party audit records are immutable');
                    END"""
                )
                conn.execute(
                    """CREATE TRIGGER IF NOT EXISTS trg_party_audit_no_delete
                    BEFORE DELETE ON party_audit BEGIN
                        SELECT RAISE(ABORT, 'party audit records are immutable');
                    END"""
                )
                conn.execute(
                    """CREATE TRIGGER IF NOT EXISTS trg_parties_no_hard_delete
                    BEFORE DELETE ON parties BEGIN
                        SELECT RAISE(ABORT, 'party records must be deactivated, not deleted');
                    END"""
                )
                conn.execute(
                    "INSERT INTO schema_migrations(version,applied_at,description) VALUES(1,?,?)",
                    (now_text, "ایجاد دفتر اشخاص، نقش‌های طرف‌حساب و سابقهٔ تغییرات"),
                )
                conn.execute("PRAGMA user_version = 1")
                current = 1
            if current < 2:
                # The unique party_number index already exists, but this
                # covering order index makes the active/inactive register page
                # stable and inexpensive on large registries.
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS ix_parties_status_number "
                    "ON parties(is_active, party_number DESC)"
                )
                conn.execute(
                    "INSERT OR IGNORE INTO schema_migrations(version,applied_at,description) VALUES(2,?,?)",
                    (now_text, "بهینه‌سازی فهرست اشخاص و جست‌وجوی نرمال‌شده در SQLite"),
                )
                conn.execute("PRAGMA user_version = 2")
            if current < 3:
                columns = {row[1] for row in conn.execute("PRAGMA table_info(parties)").fetchall()}
                if "mobile_verified_at" not in columns:
                    conn.execute("ALTER TABLE parties ADD COLUMN mobile_verified_at TEXT NOT NULL DEFAULT ''")
                conn.execute(
                    "INSERT OR IGNORE INTO schema_migrations(version,applied_at,description) VALUES(3,?,?)",
                    (now_text, "افزودن وضعیت تأیید شماره موبایل با رمز یک‌بارمصرف"),
                )
                conn.execute("PRAGMA user_version = 3")
                current = 3
            if current < 4:
                columns = {row[1] for row in conn.execute("PRAGMA table_info(parties)").fetchall()}
                if "custom_code" not in columns:
                    conn.execute("ALTER TABLE parties ADD COLUMN custom_code TEXT NOT NULL DEFAULT ''")
                conn.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS ux_parties_custom_code "
                    "ON parties(custom_code) WHERE custom_code <> ''"
                )
                conn.execute(
                    "INSERT OR IGNORE INTO schema_migrations(version,applied_at,description) VALUES(4,?,?)",
                    (now_text, "افزودن کد اختصاصی یکتای طرف‌حساب برای شماره‌گذاری بارنامه"),
                )
                conn.execute("PRAGMA user_version = 4")
            if current < 5:
                # Custom party codes are now application-assigned only. Rebuild
                # the complete code series in stable register order. A temporary
                # unique value avoids collisions while the unique index remains
                # enabled; party IDs and already-issued document numbers are not
                # rewritten by this migration.
                rows = conn.execute(
                    "SELECT id,custom_code FROM parties ORDER BY party_number ASC,created_at ASC,id ASC"
                ).fetchall()
                if rows:
                    for row in rows:
                        conn.execute(
                            "UPDATE parties SET custom_code=? WHERE id=?",
                            ("__AUTO_CODE_REBUILD__" + str(row["id"]), str(row["id"])),
                        )
                    for sequence, row in enumerate(rows, start=1):
                        party_id = str(row["id"])
                        conn.execute(
                            "UPDATE parties SET custom_code=?,updated_at=?,updated_by_user_id=? WHERE id=?",
                            (str(sequence), now_text, "system:migration", party_id),
                        )
                        conn.execute(
                            "INSERT INTO party_audit(id,party_id,occurred_at,actor_user_id,event_type,changed_fields_json) "
                            "VALUES(?,?,?,?,?,?)",
                            (uuid.uuid4().hex, party_id, now_text, "system:migration",
                             "بازشماری خودکار کد اختصاصی", json.dumps(["custom_code"], ensure_ascii=False)),
                        )
                conn.execute(
                    "INSERT OR IGNORE INTO schema_migrations(version,applied_at,description) VALUES(5,?,?)",
                    (now_text, "بازشماری ترتیبی تمام کدهای اختصاصی و غیرقابل‌ویرایش‌کردن آن‌ها"),
                )
                conn.execute("PRAGMA user_version = 5")
                current = 5
            if current < 6:
                # Add the broker role without losing any existing party-role assignments.
                # SQLite CHECK constraints require rebuilding the small child table.
                conn.execute("""CREATE TABLE party_roles_v6 (
                    party_id TEXT NOT NULL,
                    role_code TEXT NOT NULL CHECK (role_code IN ('customer','supplier','cargo_owner','broker')),
                    assigned_at TEXT NOT NULL,
                    assigned_by_user_id TEXT NOT NULL,
                    PRIMARY KEY (party_id, role_code),
                    FOREIGN KEY (party_id) REFERENCES parties(id) ON DELETE RESTRICT
                )""")
                conn.execute("""INSERT INTO party_roles_v6(party_id,role_code,assigned_at,assigned_by_user_id)
                    SELECT party_id,role_code,assigned_at,assigned_by_user_id FROM party_roles""")
                conn.execute("DROP TABLE party_roles")
                conn.execute("ALTER TABLE party_roles_v6 RENAME TO party_roles")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_party_roles_role ON party_roles(role_code, party_id)")
                conn.execute(
                    "INSERT OR IGNORE INTO schema_migrations(version,applied_at,description) VALUES(6,?,?)",
                    (now_text, "افزودن نقش واسطه‌گر به دفتر اشخاص بدون تغییر نقش‌ها و رکوردهای قبلی"),
                )
                conn.execute("PRAGMA user_version = 6")

    def close(self):
        self.connection.close()


class PartyService(object):
    """Validation, search and controlled updates for customer/supplier/cargo-owner records."""

    def __init__(self, database):
        self.database = database

    @staticmethod
    def validate(payload):
        data = dict(payload or {})
        party_type = str(data.get("party_type") or "").strip()
        if party_type not in PARTY_TYPES:
            raise PartyValidationError("نوع شخص را مشخص کنید.")

        display_name = normalize_persian_display(data.get("display_name", "")).strip()
        if not display_name or len(display_name) > 200:
            raise PartyValidationError("نام شخص یا شرکت را وارد کنید؛ حداکثر ۲۰۰ نویسه مجاز است.")

        roles = tuple(sorted(set(str(item) for item in (data.get("roles") or ()))))
        if not roles:
            raise PartyValidationError("حداقل یک نقش برای شخص انتخاب کنید.")
        invalid_roles = set(roles) - set(PARTY_ROLES)
        if invalid_roles:
            raise PartyValidationError("یکی از نقش‌های انتخاب‌شده معتبر نیست.")

        # Deliberately ignore any custom_code supplied by UI/import/API callers.
        # The code is assigned by this service and is never operator-editable.
        custom_code = ""

        identity = _digits(data.get("national_or_company_id"))
        if identity and not identity.isdigit():
            raise PartyValidationError("شناسهٔ ملی یا کد ملی باید فقط شامل رقم باشد.")
        if identity:
            expected = 10 if party_type == "حقیقی" else 11
            if len(identity) != expected:
                label = "کد ملی ۱۰ رقمی" if party_type == "حقیقی" else "شناسهٔ ملی ۱۱ رقمی"
                raise PartyValidationError("{} را دقیقاً وارد کنید.".format(label))

        economic = _digits(data.get("economic_code"))
        if economic and (not economic.isdigit() or not 5 <= len(economic) <= 20):
            raise PartyValidationError("کد اقتصادی باید بین ۵ تا ۲۰ رقم باشد.")

        registration = _digits(data.get("registration_number"))
        if registration and (party_type != "حقوقی" or not registration.isdigit()):
            raise PartyValidationError("شمارهٔ ثبت فقط برای شخص حقوقی و به‌صورت عددی قابل ثبت است.")

        def phone(field):
            raw = _digits(data.get(field))
            digits = re.sub(r"[^0-9]", "", raw)
            if digits and not 7 <= len(digits) <= 15:
                raise PartyValidationError("شماره‌های تماس باید بین ۷ تا ۱۵ رقم باشند.")
            return digits

        email = str(data.get("email") or "").strip()
        if email and not re.match(r"^[^\s@]+@[^\s@]+\.[^\s@]+$", email):
            raise PartyValidationError("قالب نشانی رایانامه معتبر نیست.")

        text_fields = ("province", "city", "postal_code", "address", "notes")
        normalized = {}
        for name in text_fields:
            value = str(data.get(name) or "").strip()
            normalized[name] = _digits(value) if name == "postal_code" else normalize_persian_display(value)
        if normalized["postal_code"] and (not normalized["postal_code"].isdigit() or len(normalized["postal_code"]) != 10):
            raise PartyValidationError("کد پستی باید ۱۰ رقم باشد.")

        return {
            "party_type": party_type,
            "display_name": display_name,
            "custom_code": custom_code,
            "national_or_company_id": identity,
            "economic_code": economic,
            "registration_number": registration,
            "phone_primary": phone("phone_primary"),
            "phone_secondary": phone("phone_secondary"),
            "mobile": phone("mobile"),
            "email": email,
            "province": normalized["province"],
            "city": normalized["city"],
            "postal_code": normalized["postal_code"],
            "address": normalized["address"],
            "notes": normalized["notes"],
            "roles": roles,
        }

    @staticmethod
    def _audit(conn, party_id, actor_user_id, event_type, changed_fields, now_text):
        conn.execute(
            "INSERT INTO party_audit(id,party_id,occurred_at,actor_user_id,event_type,changed_fields_json) "
            "VALUES(?,?,?,?,?,?)",
            (uuid.uuid4().hex, party_id, now_text, actor_user_id, event_type,
             json.dumps(sorted(set(changed_fields or ())), ensure_ascii=False)),
        )

    @staticmethod
    def _next_free_custom_code(conn, preferred=None):
        """Return the next unused numeric code; manual values are never accepted."""
        used = {str(row[0] or "").strip() for row in conn.execute(
            "SELECT custom_code FROM parties WHERE custom_code<>''"
        ).fetchall()}
        numeric = []
        for value in used:
            if value.isdigit():
                try:
                    numeric.append(int(value))
                except ValueError:
                    pass
        candidate = max(numeric or [0]) + 1
        while str(candidate) in used:
            candidate += 1
        return str(candidate)

    def ensure_custom_code(self, party_id, actor_user_id="system"):
        """Ensure a party has a service-assigned numeric code for document numbering."""
        now = _now_text()
        with self.database.transaction() as conn:
            row = conn.execute(
                "SELECT id,party_number,custom_code FROM parties WHERE id=?", (str(party_id or ""),)
            ).fetchone()
            if row is None:
                raise PartyValidationError("طرف‌حساب برای تخصیص کد اختصاصی پیدا نشد.")
            current = str(row["custom_code"] or "").strip()
            if current:
                return current
            code = self._next_free_custom_code(conn, row["party_number"])
            conn.execute(
                "UPDATE parties SET custom_code=?,updated_at=?,updated_by_user_id=? WHERE id=? AND custom_code=''",
                (code, now, str(actor_user_id or "system"), str(party_id)),
            )
            self._audit(conn, str(party_id), str(actor_user_id or "system"),
                        "تخصیص خودکار کد اختصاصی", ("custom_code",), now)
            saved = conn.execute("SELECT custom_code FROM parties WHERE id=?", (str(party_id),)).fetchone()
            return str(saved[0] or code)


    MOBILE_DUPLICATE_MESSAGE = (
        "شماره موبایل قبلاً یا در یکی از فیلدهای تلفن طرف‌حساب دیگری ثبت شده است. "
        "هر شمارهٔ تماس باید فقط به یک طرف‌حساب تعلق داشته باشد؛ تلفن اصلی، تلفن دوم و موبایل را بررسی کنید."
    )

    @staticmethod
    def _contact_phone_key(value):
        """Canonical comparison key for Iranian landline/mobile variants.

        Formatting, Persian/Arabic digits, and Iran prefixes are ignored. Stored
        contact values are not rewritten; the key is used only for uniqueness.
        """
        digits = re.sub(r"\D", "", _digits(value))
        if not digits:
            return ""
        # Treat international access prefix (00) and leading plus as equivalent;
        # a plus sign has already been removed by the digits-only normalization.
        if digits.startswith("00") and len(digits) > 10:
            digits = digits[2:]
        # Iranian international forms may appear with or without a national trunk
        # zero after +98/0098. Normalize both to the same domestic key.
        if digits.startswith("98") and len(digits) in (12, 13):
            digits = digits[2:]
            if digits.startswith("0"):
                digits = digits[1:]
        if len(digits) == 10:
            # Iranian national landline/mobile numbers without the trunk zero.
            digits = "0" + digits
        return digits

    def _assert_contact_numbers_unique(self, conn, contact_values, exclude_party_id=""):
        """Enforce cross-field phone uniqueness for active and inactive parties.

        Every non-empty phone_primary/phone_secondary/mobile value is treated as
        a single identity key. This prevents a number from being reused under a
        different field, and also catches duplicates across fields on one party.
        """
        fields = ("phone_primary", "phone_secondary", "mobile")
        candidates = []
        seen_candidate = set()
        for field in fields:
            value = str((contact_values or {}).get(field) or "").strip()
            key = self._contact_phone_key(value)
            if not key:
                continue
            if key in seen_candidate:
                raise PartyValidationError(self.MOBILE_DUPLICATE_MESSAGE)
            seen_candidate.add(key)
            candidates.append((field, key))
        if not candidates:
            return
        rows = conn.execute(
            "SELECT id,phone_primary,phone_secondary,mobile FROM parties WHERE id<>?",
            (str(exclude_party_id or ""),),
        ).fetchall()
        for row in rows:
            for field in fields:
                stored_key = self._contact_phone_key(row[field])
                if stored_key and any(stored_key == candidate_key for _candidate_field, candidate_key in candidates):
                    raise PartyValidationError(self.MOBILE_DUPLICATE_MESSAGE)

    def _assert_mobile_unique(self, conn, mobile, exclude_party_id=""):
        """Compatibility wrapper used by OTP and activation paths."""
        self._assert_contact_numbers_unique(conn, {"mobile": mobile}, exclude_party_id=exclude_party_id)

    def create_party(self, actor_user_id, payload):
        data = self.validate(payload)
        now = _now_text()
        party_id = uuid.uuid4().hex
        try:
            with self.database.transaction() as conn:
                next_number = int(conn.execute(
                    "SELECT COALESCE(MAX(party_number),0)+1 FROM parties"
                ).fetchone()[0])
                # Party-specific document codes are mandatory. Ignore any value
                # entered through a stale form or API; allocate from the server-side
                # sequence only, independent of the operator's input.
                data["custom_code"] = self._next_free_custom_code(conn, next_number)
                self._assert_contact_numbers_unique(conn, data)
                fields = (
                    "party_type", "display_name", "custom_code", "national_or_company_id", "economic_code",
                    "registration_number", "phone_primary", "phone_secondary", "mobile", "email",
                    "province", "city", "postal_code", "address", "notes",
                )
                values = [data[key] for key in fields]
                conn.execute(
                    "INSERT INTO parties(id,party_number," + ",".join(fields) +
                    ",is_active,created_at,updated_at,created_by_user_id,updated_by_user_id) "
                    "VALUES(?, ?, " + ",".join(["?"] * len(fields)) + ",1,?,?,?,?)",
                    [party_id, next_number] + values + [now, now, actor_user_id, actor_user_id],
                )
                for role in data["roles"]:
                    conn.execute(
                        "INSERT INTO party_roles(party_id,role_code,assigned_at,assigned_by_user_id) VALUES(?,?,?,?)",
                        (party_id, role, now, actor_user_id),
                    )
                self._audit(conn, party_id, actor_user_id, "ایجاد", fields + ("roles",), now)
        except sqlite3.IntegrityError as exc:
            message = str(exc)
            if "ux_parties_identity" in message or "parties.national_or_company_id" in message:
                raise PartyValidationError("این کد ملی یا شناسهٔ ملی قبلاً برای شخص دیگری ثبت شده است.")
            if "ux_parties_custom_code" in message or "parties.custom_code" in message:
                raise PartyValidationError("این کد اختصاصی قبلاً برای طرف‌حساب دیگری ثبت شده است.")
            raise PartyValidationError("ثبت شخص انجام نشد؛ اطلاعات تکراری یا ناسازگار است.")
        return self.get_party(party_id)

    def update_party(self, actor_user_id, party_id, payload):
        data = self.validate(payload)
        now = _now_text()
        fields = (
            "party_type", "display_name", "national_or_company_id", "economic_code",
            "registration_number", "phone_primary", "phone_secondary", "mobile", "email",
            "province", "city", "postal_code", "address", "notes",
        )
        try:
            with self.database.transaction() as conn:
                row = conn.execute("SELECT * FROM parties WHERE id=?", (party_id,)).fetchone()
                if row is None:
                    raise PartyValidationError("شخص موردنظر پیدا نشد.")
                if not row["is_active"]:
                    raise PartyValidationError("شخص غیرفعال است؛ ابتدا آن را فعال کنید.")
                old_roles = tuple(r[0] for r in conn.execute(
                    "SELECT role_code FROM party_roles WHERE party_id=? ORDER BY role_code", (party_id,)
                ).fetchall())
                changed = [key for key in fields if row[key] != data[key]]
                clear_mobile_verification = row["mobile"] != data["mobile"]
                # Re-check all writes, not only phone changes: imported legacy data may
                # already contain duplicate mobile identities and must not be perpetuated.
                self._assert_contact_numbers_unique(conn, data, exclude_party_id=party_id)
                if clear_mobile_verification and row["mobile_verified_at"]:
                    changed.append("mobile_verified_at")
                if old_roles != data["roles"]:
                    changed.append("roles")
                conn.execute(
                    "UPDATE parties SET " + ",".join(key + "=?" for key in fields) +
                    ",mobile_verified_at=CASE WHEN ? THEN '' ELSE mobile_verified_at END,"
                    "updated_at=?,updated_by_user_id=? WHERE id=?",
                    [data[key] for key in fields] + [1 if clear_mobile_verification else 0,
                     now, actor_user_id, party_id],
                )
                if old_roles != data["roles"]:
                    conn.execute("DELETE FROM party_roles WHERE party_id=?", (party_id,))
                    for role in data["roles"]:
                        conn.execute(
                            "INSERT INTO party_roles(party_id,role_code,assigned_at,assigned_by_user_id) VALUES(?,?,?,?)",
                            (party_id, role, now, actor_user_id),
                        )
                if changed:
                    self._audit(conn, party_id, actor_user_id, "ویرایش", changed, now)
        except sqlite3.IntegrityError as exc:
            message = str(exc)
            if "ux_parties_identity" in message or "parties.national_or_company_id" in message:
                raise PartyValidationError("این کد ملی یا شناسهٔ ملی برای شخص دیگری ثبت شده است.")
            if "ux_parties_custom_code" in message or "parties.custom_code" in message:
                raise PartyValidationError("این کد اختصاصی قبلاً برای طرف‌حساب دیگری ثبت شده است.")
            raise PartyValidationError("ویرایش شخص انجام نشد؛ اطلاعات تکراری یا ناسازگار است.")
        return self.get_party(party_id)

    def mark_mobile_verified(self, party_id, phone, verified_at=None, actor_user_id="system"):
        """Record OTP verification only when the verified phone still matches the party."""
        from .messaging import normalize_phone
        normalized_phone = normalize_phone(phone)
        if not normalized_phone:
            raise PartyValidationError("شماره موبایل برای ثبت تأیید معتبر نیست.")
        stamp = str(verified_at or _now_text())
        with self.database.transaction() as conn:
            row = conn.execute(
                "SELECT mobile,mobile_verified_at,phone_primary,phone_secondary FROM parties WHERE id=?", (str(party_id),)
            ).fetchone()
            if row is None:
                raise PartyValidationError("طرف حساب موردنظر پیدا نشد.")
            if normalize_phone(row["mobile"]) != normalized_phone:
                raise PartyValidationError("شماره موبایل پس از ارسال رمز تغییر کرده است؛ دوباره رمز درخواست کنید.")
            self._assert_contact_numbers_unique(conn, dict(row), exclude_party_id=party_id)
            if row["mobile_verified_at"]:
                return self.get_party(party_id)
            conn.execute(
                "UPDATE parties SET mobile_verified_at=?,updated_at=?,updated_by_user_id=? WHERE id=?",
                (stamp, _now_text(), str(actor_user_id or "system"), str(party_id)),
            )
            self._audit(conn, party_id, actor_user_id or "system", "تأیید شماره موبایل با رمز یک‌بارمصرف",
                        ("mobile_verified_at",), _now_text())
        return self.get_party(party_id)

    def set_active(self, actor_user_id, party_id, active):
        now = _now_text()
        with self.database.transaction() as conn:
            row = conn.execute("SELECT is_active FROM parties WHERE id=?", (party_id,)).fetchone()
            if row is None:
                raise PartyValidationError("شخص موردنظر پیدا نشد.")
            wanted = 1 if active else 0
            if int(row["is_active"]) == wanted:
                return self.get_party(party_id)
            if wanted:
                contact_row = conn.execute(
                    "SELECT phone_primary,phone_secondary,mobile FROM parties WHERE id=?", (party_id,)
                ).fetchone()
                self._assert_contact_numbers_unique(
                    conn, dict(contact_row) if contact_row else {}, exclude_party_id=party_id
                )
            conn.execute(
                "UPDATE parties SET is_active=?,updated_at=?,updated_by_user_id=? WHERE id=?",
                (wanted, now, actor_user_id, party_id),
            )
            self._audit(conn, party_id, actor_user_id,
                        "فعال‌سازی" if active else "غیرفعال‌سازی", ("is_active",), now)
        return self.get_party(party_id)

    def get_party(self, party_id):
        row = self.database.connection.execute(
            "SELECT * FROM parties WHERE id=?", (party_id,)
        ).fetchone()
        if row is None:
            return None
        result = dict(row)
        role_rows = self.database.connection.execute(
            "SELECT role_code FROM party_roles WHERE party_id=? ORDER BY role_code", (party_id,)
        ).fetchall()
        result["roles"] = tuple(row[0] for row in role_rows)
        result["role_titles"] = tuple(PARTY_ROLES.get(code, code) for code in result["roles"])
        return result

    def list_parties(self, search="", role="", party_type="", status="فعال",
                     limit=None, offset=0):
        """List parties with optional SQL-side paging.

        ``limit=None`` preserves the historical complete-list contract for
        callers that prepare full exports or reports. Interactive screens may
        pass a limit/offset pair. Persian-aware search executes in SQLite via
        the same ``search_matches`` implementation used by legacy callers.
        """
        clauses = []
        params = []
        if status == "فعال":
            clauses.append("p.is_active=1")
        elif status == "غیرفعال":
            clauses.append("p.is_active=0")
        if party_type in PARTY_TYPES:
            clauses.append("p.party_type=?")
            params.append(party_type)
        if role in PARTY_ROLES:
            clauses.append("EXISTS (SELECT 1 FROM party_roles rf WHERE rf.party_id=p.id AND rf.role_code=?)")
            params.append(role)
        if str(search or "").strip():
            clauses.append("""rasme_search_matches(
                ?, p.display_name, p.custom_code, p.national_or_company_id, p.mobile,
                p.phone_primary, p.phone_secondary, p.email,
                CAST(p.party_number AS TEXT),
                COALESCE((SELECT group_concat(
                    CASE pr.role_code
                        WHEN 'customer' THEN 'مشتری'
                        WHEN 'supplier' THEN 'تأمین‌کننده'
                        WHEN 'cargo_owner' THEN 'صاحب بار'
                        WHEN 'broker' THEN 'واسطه‌گر'
                        ELSE pr.role_code END, ' ')
                    FROM party_roles pr WHERE pr.party_id=p.id),'')
            )=1""")
            params.append(str(search))
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = """SELECT p.*,
                        COALESCE((SELECT group_concat(role_code, ',') FROM party_roles pr WHERE pr.party_id=p.id),'') AS role_codes
                 FROM parties p {} ORDER BY p.party_number DESC""".format(where)
        if limit is not None:
            safe_limit = max(1, min(5000, int(limit)))
            safe_offset = max(0, int(offset or 0))
            sql += " LIMIT ? OFFSET ?"
            params.extend((safe_limit, safe_offset))
        rows = self.database.connection.execute(sql, params).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["roles"] = tuple(code for code in item.pop("role_codes").split(",") if code)
            item["role_titles"] = tuple(PARTY_ROLES[code] for code in item["roles"])
            result.append(item)
        return result

    def get_audit(self, party_id):
        rows = self.database.connection.execute(
            "SELECT occurred_at,actor_user_id,event_type,changed_fields_json FROM party_audit "
            "WHERE party_id=? ORDER BY occurred_at DESC,id DESC", (party_id,)
        ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["changed_fields"] = tuple(json.loads(item.pop("changed_fields_json")))
            result.append(item)
        return result
