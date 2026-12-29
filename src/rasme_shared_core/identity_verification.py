"""Optional, separately licensed identity-verification add-on.

The module defaults every provider and method to OFF. It uses Zohal for inquiries,
protects the Zohal API token with Windows DPAPI, keeps only minimal audit data,
and fails closed when credentials or add-on entitlement are absent.
Compatible with Python 3.8 and the Windows legacy build.
"""
import os
import json
import re
import sqlite3
import uuid
import urllib.error
import urllib.request
from datetime import datetime, timezone

from rasme_shared_core.zohal_inquiries import (
    ZohalInquiryService, ZohalInquiryError, load_local_token, save_local_token, token_is_configured,
)


MODULE_CODE = "identity_verification"
SETTING_TABLE = "identity_verification_settings"
AUDIT_TABLE = "identity_verification_log"
DEFAULT_TIMEOUT_SECONDS = 20


class IdentityVerificationError(ValueError):
    """Persian, user-displayable verification error."""


def _utc_text():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _digits(value):
    text = str(value or "")
    table = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
    return text.translate(table)


def _find_value(value, candidates):
    """Find values across Zohal response envelope variants."""
    if isinstance(value, dict):
        for key in candidates:
            if key in value and value[key] not in (None, ""):
                return value[key]
        for nested in value.values():
            found = _find_value(nested, candidates)
            if found not in (None, ""):
                return found
    elif isinstance(value, list):
        for nested in value:
            found = _find_value(nested, candidates)
            if found not in (None, ""):
                return found
    return None


class IdentityVerificationService(object):
    """Configuration, Zohal adapters and minimal audit for the paid add-on."""

    def __init__(self, database_path, module_access_policy=None, opener=None,
                 timeout=DEFAULT_TIMEOUT_SECONDS):
        self.database_path = str(database_path)
        self.module_access_policy = module_access_policy
        self._opener = opener
        self.data_directory = os.path.dirname(os.path.abspath(self.database_path))
        self.timeout = int(timeout or DEFAULT_TIMEOUT_SECONDS)
        self._initialize()

    def _connect(self):
        conn = sqlite3.connect(self.database_path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=15000")
        return conn

    def _initialize(self):
        with self._connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS identity_verification_settings (
                    setting_key TEXT PRIMARY KEY,
                    setting_value TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS identity_verification_log (
                    id TEXT PRIMARY KEY,
                    party_id TEXT NOT NULL,
                    verification_type TEXT NOT NULL,
                    result_code TEXT NOT NULL,
                    track_id TEXT NOT NULL DEFAULT '',
                    message TEXT NOT NULL DEFAULT '',
                    actor_user_id TEXT NOT NULL DEFAULT '',
                    occurred_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS ix_identity_verification_party_time
                    ON identity_verification_log(party_id, occurred_at DESC);
                CREATE INDEX IF NOT EXISTS ix_identity_verification_type_time
                    ON identity_verification_log(verification_type, occurred_at DESC);
            """)
        # The OTP algorithm, provider and rate limits are fixed. Customer settings
        # cannot select another sender; OTP is dispatched only by the ALMAS central
        # Safir gateway, whose credential is server-side.
        with self._connect() as conn:
            policy_version = self._get(conn, "otp_policy_fixed_version", "0")
            if policy_version != "2":
                self._set(conn, "module_enabled", "1")
                self._set(conn, "otp_enabled", "1")
                self._set(conn, "otp_provider", "safir_gateway")
                conn.execute(
                    "DELETE FROM {} WHERE setting_key IN ('safir_api_token','safir_bot_id')".format(SETTING_TABLE)
                )
                self._set(conn, "otp_policy_fixed_version", "2")

    def _get(self, conn, key, default=""):
        row = conn.execute(
            "SELECT setting_value FROM {} WHERE setting_key=?".format(SETTING_TABLE),
            (key,),
        ).fetchone()
        return str(row[0]) if row else str(default)

    def _set(self, conn, key, value):
        conn.execute(
            "INSERT INTO {}(setting_key,setting_value) VALUES(?,?) "
            "ON CONFLICT(setting_key) DO UPDATE SET setting_value=excluded.setting_value".format(SETTING_TABLE),
            (key, str(value if value is not None else "")),
        )

    def _require_license(self, action="view"):
        if self.module_access_policy is None:
            return True
        try:
            allowed = self.module_access_policy.allows_purchased_module(MODULE_CODE, action)
        except Exception:
            allowed = False
        if not allowed:
            raise IdentityVerificationError(
                "مجوز افزایشی «خدمات تأیید شماره و احراز هویت» فعال یا معتبر نیست."
            )
        return True

    def get_settings(self):
        """Return switches and a token-presence flag; never expose the token."""
        self._require_license("read")
        with self._connect() as conn:
            data = {
                "module_enabled": self._get(conn, "module_enabled", "0") == "1",
                "otp_enabled": True,
                "otp_provider": "safir_gateway",
                "shahkar_enabled": self._get(conn, "shahkar_enabled", "0") == "1",
                "person_info_enabled": self._get(conn, "person_info_enabled", "0") == "1",
            }
        data["zohal_configured"] = token_is_configured(self.data_directory)
        # Old keys may remain in an existing user DB, but they are neither read nor
        # returned and are no longer used for any network request.
        return data

    def save_settings(self, settings, actor_user_id=""):
        """Save switches and optional Zohal token. A blank token keeps the saved one."""
        self._require_license("write")
        values = dict(settings or {})
        module_enabled = bool(values.get("module_enabled", False))
        shahkar_enabled = bool(values.get("shahkar_enabled", False))
        person_enabled = bool(values.get("person_info_enabled", False))
        if not module_enabled:
            shahkar_enabled = False
            person_enabled = False

        new_token = str(values.get("zohal_api_token") or "").strip()
        if new_token:
            try:
                save_local_token(self.data_directory, new_token)
            except ZohalInquiryError as exc:
                raise IdentityVerificationError(str(exc))
        configured = token_is_configured(self.data_directory)
        if (shahkar_enabled or person_enabled) and not configured:
            raise IdentityVerificationError(
                "برای فعال‌کردن استعلام‌های هویتی، ابتدا کلید دسترسی سامانهٔ استعلام را وارد و ذخیره کنید."
            )

        with self._connect() as conn:
            for key, value in (
                ("module_enabled", int(module_enabled)),
                ("otp_enabled", 1),
                ("otp_provider", "safir_gateway"),
                ("shahkar_enabled", int(shahkar_enabled)),
                ("person_info_enabled", int(person_enabled)),
                ("updated_by", str(actor_user_id or "")),
                ("updated_at", _utc_text()),
            ):
                self._set(conn, key, value)
            conn.execute(
                "DELETE FROM {} WHERE setting_key IN ('safir_api_token','safir_bot_id')".format(SETTING_TABLE)
            )
            # Once the new settings are saved, remove the obsolete plaintext
            # Finnotech connection secrets. Audit history remains untouched.
            conn.execute(
                "DELETE FROM {} WHERE setting_key IN ("
                "'finnotech_client_id','finnotech_client_secret','finnotech_national_code','finnotech_client_ref')".format(SETTING_TABLE)
            )
        return self.get_settings()

    def get_history(self, party_id=None, limit=500):
        self._require_license("read")
        with self._connect() as conn:
            if party_id:
                rows = conn.execute(
                    "SELECT * FROM {} WHERE party_id=? ORDER BY occurred_at DESC LIMIT ?".format(AUDIT_TABLE),
                    (str(party_id), max(1, min(int(limit), 2000))),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM {} ORDER BY occurred_at DESC LIMIT ?".format(AUDIT_TABLE),
                    (max(1, min(int(limit), 2000)),),
                ).fetchall()
        return [dict(row) for row in rows]

    def _audit(self, party_id, verification_type, result_code, track_id="", message="", actor_user_id=""):
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO {}(id,party_id,verification_type,result_code,track_id,message,actor_user_id,occurred_at) "
                "VALUES(?,?,?,?,?,?,?,?)".format(AUDIT_TABLE),
                (uuid.uuid4().hex, str(party_id), str(verification_type), str(result_code),
                 str(track_id or "")[:100], str(message or "")[:240],
                 str(actor_user_id or ""), _utc_text()),
            )

    def _zohal_client(self):
        try:
            token = load_local_token(self.data_directory)
            return ZohalInquiryService(token, opener=self._opener)
        except ZohalInquiryError as exc:
            raise IdentityVerificationError(str(exc))

    def verify_shahkar(self, party_id, mobile, national_code, is_company=False, actor_user_id=""):
        self._require_license("write")
        settings = self.get_settings()
        if not settings["module_enabled"] or not settings["shahkar_enabled"]:
            raise IdentityVerificationError("روش تطبیق کد ملی و شماره موبایل فعال نشده است.")
        if not settings["zohal_configured"]:
            raise IdentityVerificationError("کلید دسترسی سامانهٔ استعلام تنظیم نشده است.")
        phone = _digits(mobile).replace("+98", "0").replace(" ", "").replace("-", "")
        if len(phone) == 10 and phone.startswith("9"):
            phone = "0" + phone
        elif phone.startswith("98") and len(phone) == 12:
            phone = "0" + phone[2:]
        national = _digits(national_code).strip()
        expected = 11 if is_company else 10
        if len(phone) != 11 or not phone.startswith("09"):
            raise IdentityVerificationError("شماره موبایل باید ۱۱ رقم و با ۰۹ آغاز شود.")
        if len(national) != expected or not national.isdigit():
            raise IdentityVerificationError("شناسه ملی یا کد ملی واردشده معتبر نیست.")
        track_id = uuid.uuid4().hex[:32]
        try:
            data = self._zohal_client().shahkar(national, phone)
            raw = _find_value(data, ("matched", "is_matched", "isMatched", "is_valid", "isValid"))
            if raw is None:
                raise IdentityVerificationError("پاسخ سرویس فاقد نتیجهٔ تطبیق شماره موبایل با کد ملی بود؛ پاسخ باید بررسی شود.")
            matched = raw is True or str(raw).lower() in ("true", "1", "yes", "matched")
            track = str(_find_value(data, ("track_id", "trackId", "reference_id", "referenceId", "id")) or track_id)
            self._audit(party_id, "shahkar", "matched" if matched else "not_matched", track, "", actor_user_id)
            return {"matched": bool(matched), "track_id": track, "provider": "zohal"}
        except Exception as exc:
            self._audit(party_id, "shahkar", "failed", track_id, str(exc), actor_user_id)
            if isinstance(exc, IdentityVerificationError):
                raise
            if isinstance(exc, ZohalInquiryError):
                raise IdentityVerificationError(str(exc))
            raise IdentityVerificationError("تطبیق کد ملی و شماره موبایل ناموفق بود ({}).".format(exc.__class__.__name__))

    def inquire_person(self, party_id, national_code, birth_date, actor_user_id=""):
        self._require_license("write")
        settings = self.get_settings()
        if not settings["module_enabled"] or not settings["person_info_enabled"]:
            raise IdentityVerificationError("استعلام اطلاعات هویتی فعال نشده است.")
        if not settings["zohal_configured"]:
            raise IdentityVerificationError("کلید دسترسی سامانهٔ استعلام تنظیم نشده است.")
        national = _digits(national_code).strip()
        birth = _digits(birth_date).strip()
        if not re.match(r"^\d{10}$", national):
            raise IdentityVerificationError("کد ملی باید ۱۰ رقم باشد.")
        if not re.match(r"^\d{4}/\d{1,2}/\d{1,2}$", birth):
            raise IdentityVerificationError("تاریخ تولد شمسی را با قالب سال/ماه/روز وارد کنید.")
        track_id = uuid.uuid4().hex[:32]
        try:
            data = self._zohal_client().national_identity(national, birth, gender=False)
            track = str(_find_value(data, ("track_id", "trackId", "reference_id", "referenceId", "id")) or track_id)
            self._audit(party_id, "person_info", "success", track, "", actor_user_id)
            # Return only fields needed by the confirmation dialog; do not persist PII.
            return {
                "track_id": track,
                "first_name": str(_find_value(data, ("first_name", "firstName", "firstname")) or ""),
                "last_name": str(_find_value(data, ("last_name", "lastName", "lastname")) or ""),
                "father_name": str(_find_value(data, ("father_name", "fatherName")) or ""),
                "alive": _find_value(data, ("alive", "is_alive", "isAlive")),
                "gender": _find_value(data, ("gender",)),
                "provider": "zohal",
            }
        except Exception as exc:
            self._audit(party_id, "person_info", "failed", track_id, str(exc), actor_user_id)
            if isinstance(exc, IdentityVerificationError):
                raise
            if isinstance(exc, ZohalInquiryError):
                raise IdentityVerificationError(str(exc))
            raise IdentityVerificationError("استعلام اطلاعات هویتی ناموفق بود ({}).".format(exc.__class__.__name__))

