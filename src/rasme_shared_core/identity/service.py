"""Application services for initial owner setup, authentication and RBAC."""
import hashlib
import hmac
import json
import secrets
import unicodedata
import uuid
from datetime import datetime, timedelta, timezone

from .permissions import PERMISSIONS, ROLE_DEFINITIONS
from .passwords import (
    DEFAULT_ITERATIONS, hash_password,
    hash_recovery_code, validate_password, verify_password,
)
from rasme_shared_core.persian_text import normalize_persian_display, normalize_persian_letters


class IdentityError(Exception):
    """Base error for identity and access-control operations."""


class AuthenticationError(IdentityError):
    """Credentials or account state do not permit sign-in."""


class AuthorizationError(IdentityError):
    """The current user does not have the permission for an operation."""


class SetupAlreadyCompletedError(IdentityError):
    """Initial owner has already been created."""


class IdentityService(object):
    MAX_FAILED_LOGINS = 5
    LOGIN_WINDOW_MINUTES = 15
    LOGIN_LOCK_MINUTES = 15
    SESSION_HOURS = 12
    DEFAULT_IDLE_LOCK_ENABLED = True
    DEFAULT_IDLE_TIMEOUT_MINUTES = 30
    MIN_IDLE_TIMEOUT_MINUTES = 1
    MAX_IDLE_TIMEOUT_MINUTES = 120
    RECOVERY_CODE_COUNT = 10
    RECOVERY_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"

    def __init__(self, database, password_iterations=DEFAULT_ITERATIONS):
        self.database = database
        self.password_iterations = int(password_iterations)
        if self.password_iterations < 100000 or self.password_iterations > 2000000:
            raise ValueError("تنظیم تعداد دورهای هش رمز خارج از محدوده مجاز است.")
        # A dummy verification equalizes much of the timing difference for
        # unknown usernames. It is generated once per service instance.
        self._dummy_hash = hash_password(
            "dummy-password-never-used-by-a-real-account",
            iterations=self.password_iterations,
        )

    @staticmethod
    def now_utc():
        return datetime.now(timezone.utc)

    @classmethod
    def _timestamp(cls, value=None):
        value = value or cls.now_utc()
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    @staticmethod
    def normalize_username(username):
        if not isinstance(username, str):
            raise ValueError("نام کاربری باید متن باشد.")
        value = unicodedata.normalize("NFKC", username).strip()
        value = normalize_persian_letters(value).casefold()
        if len(value) < 3 or len(value) > 64:
            raise ValueError("نام کاربری باید بین ۳ تا ۶۴ نویسه باشد.")
        for char in value:
            if not (char.isalnum() or char in "._-"):
                raise ValueError("نام کاربری فقط می‌تواند شامل حروف، اعداد و نشانه‌های نقطه، خط تیره و زیرخط باشد.")
        if value.startswith((".", "-", "_")) or value.endswith((".", "-", "_")):
            raise ValueError("نام کاربری نباید با نشانه شروع یا تمام شود.")
        return value

    @staticmethod
    def _new_id(prefix):
        return "{0}-{1}".format(prefix, uuid.uuid4().hex)

    @staticmethod
    def _audit(conn, event_type, actor_user_id=None, subject_user_id=None, details=None, occurred_at=None):
        conn.execute(
            "INSERT INTO security_audit_log(id, occurred_at, actor_user_id, subject_user_id, event_type, details_json) "
            "VALUES(?, ?, ?, ?, ?, ?)",
            (
                IdentityService._new_id("audit"),
                occurred_at or IdentityService._timestamp(),
                actor_user_id,
                subject_user_id,
                event_type,
                json.dumps(details or {}, ensure_ascii=False, sort_keys=True),
            ),
        )

    def initial_setup_required(self):
        with self.database.read() as conn:
            row = conn.execute("SELECT COUNT(*) AS amount FROM users WHERE is_system_owner = 1").fetchone()
            return row["amount"] == 0

    def create_initial_owner(self, username, display_name, password, email="", phone=""):
        normalized = self.normalize_username(username)
        display_name = normalize_persian_display(display_name).strip()
        if not display_name:
            raise ValueError("نام نمایشی مدیر اصلی الزامی است.")
        if len(display_name) > 120:
            raise ValueError("نام نمایشی بیش از حد مجاز است.")
        password_value = validate_password(password, username=username)
        password_encoded = hash_password(password_value, iterations=self.password_iterations)
        now_text = self._timestamp()
        user_id = self._new_id("usr")
        recovery_codes = self._make_recovery_codes(user_id, self.RECOVERY_CODE_COUNT)
        with self.database.transaction() as conn:
            if conn.execute("SELECT 1 FROM users LIMIT 1").fetchone():
                raise SetupAlreadyCompletedError("راه‌اندازی اولیه قبلاً انجام شده است.")
            owner_role = conn.execute("SELECT id FROM roles WHERE code = 'owner'").fetchone()
            if owner_role is None:
                raise IdentityError("نقش مدیر اصلی در کاتالوگ دسترسی موجود نیست.")
            conn.execute(
                "INSERT INTO users(id, username, username_normalized, display_name, password_hash, "
                "status, is_system_owner, must_change_password, email, phone, created_at, updated_at) "
                "VALUES(?, ?, ?, ?, ?, 'active', 1, 0, ?, ?, ?, ?)",
                (user_id, str(username).strip(), normalized, display_name, password_encoded,
                 str(email or "").strip(), str(phone or "").strip(), now_text, now_text),
            )
            initial_policy = self._read_security_settings(conn)
            conn.execute(
                "INSERT OR IGNORE INTO user_session_preferences "
                "(user_id, idle_lock_enabled, idle_timeout_minutes, updated_at) VALUES(?, ?, ?, ?)",
                (user_id, 1 if initial_policy["idle_lock_enabled"] else 0,
                 initial_policy["idle_timeout_minutes"], now_text),
            )
            conn.execute(
                "INSERT INTO user_roles(user_id, role_id, assigned_at, assigned_by_user_id) VALUES(?, ?, ?, NULL)",
                (user_id, owner_role["id"], now_text),
            )
            self._store_recovery_codes(conn, user_id, recovery_codes, now_text)
            self._audit(
                conn, "initial_owner_created", actor_user_id=user_id, subject_user_id=user_id,
                details={"username": str(username).strip(), "role": "owner", "recovery_codes_issued": len(recovery_codes)},
                occurred_at=now_text,
            )
        return {"user_id": user_id, "username": str(username).strip(), "recovery_codes": recovery_codes}

    def _make_recovery_codes(self, user_id, count):
        codes = []
        for _ in range(int(count)):
            raw = "".join(secrets.choice(self.RECOVERY_CODE_ALPHABET) for _ in range(16))
            formatted = "-".join((raw[:4], raw[4:8], raw[8:12], raw[12:16]))
            codes.append(formatted)
        return codes

    @staticmethod
    def _store_recovery_codes(conn, user_id, codes, now_text):
        for code in codes:
            salt = secrets.token_bytes(16)
            conn.execute(
                "INSERT INTO recovery_codes(id, user_id, code_salt, code_hash, created_at, used_at) "
                "VALUES(?, ?, ?, ?, ?, NULL)",
                (IdentityService._new_id("recovery"), user_id, salt,
                 hash_recovery_code(code, salt), now_text),
            )

    def create_user(self, actor_user_id, username, display_name, password,
                    role_codes=(), email="", phone=""):
        self._validate_actor_permission(actor_user_id, "users.create")
        normalized = self.normalize_username(username)
        display_name = normalize_persian_display(display_name).strip()
        if not display_name:
            raise ValueError("نام نمایشی کاربر الزامی است.")
        if len(display_name) > 120:
            raise ValueError("نام نمایشی بیش از حد مجاز است.")
        password_value = validate_password(password, username=username)
        password_encoded = hash_password(password_value, iterations=self.password_iterations)
        role_codes = tuple(dict.fromkeys(str(code) for code in role_codes))
        if "owner" in role_codes:
            raise AuthorizationError("نقش مدیر اصلی فقط در راه‌اندازی اولیه قابل ایجاد است.")
        now_text = self._timestamp()
        user_id = self._new_id("usr")
        with self.database.transaction() as conn:
            self._require_permission(conn, actor_user_id, "users.create")
            if role_codes:
                self._require_permission(conn, actor_user_id, "users.assign_roles")
            if conn.execute("SELECT 1 FROM users WHERE username_normalized = ?", (normalized,)).fetchone():
                raise ValueError("این نام کاربری قبلاً ثبت شده است.")
            role_rows = {}
            actor_is_owner = self._is_system_owner(conn, actor_user_id)
            actor_permissions = set(self._user_permission_codes(conn, actor_user_id))
            for code in role_codes:
                if code == "manager" and not actor_is_owner:
                    raise AuthorizationError("نقش مدیر مجموعه فقط توسط مدیر اصلی قابل تخصیص است.")
                role = conn.execute("SELECT id FROM roles WHERE code = ?", (code,)).fetchone()
                if role is None:
                    raise ValueError("نقش انتخاب‌شده وجود ندارد: {0}".format(code))
                requested = set(row["permission_code"] for row in conn.execute(
                    "SELECT permission_code FROM role_permissions WHERE role_id = ? AND allowed = 1",
                    (role["id"],),
                ).fetchall())
                if not requested.issubset(actor_permissions):
                    raise AuthorizationError("نمی‌توانید کاربری با دسترسی بالاتر از سطح دسترسی خودتان ایجاد کنید.")
                role_rows[code] = role["id"]
            conn.execute(
                "INSERT INTO users(id, username, username_normalized, display_name, password_hash, status, "
                "is_system_owner, must_change_password, email, phone, created_at, updated_at, created_by_user_id) "
                "VALUES(?, ?, ?, ?, ?, 'active', 0, 0, ?, ?, ?, ?, ?)",
                (user_id, str(username).strip(), normalized, display_name, password_encoded,
                 str(email or "").strip(), str(phone or "").strip(), now_text, now_text, actor_user_id),
            )
            initial_policy = self._read_security_settings(conn)
            conn.execute(
                "INSERT OR IGNORE INTO user_session_preferences "
                "(user_id, idle_lock_enabled, idle_timeout_minutes, updated_at) VALUES(?, ?, ?, ?)",
                (user_id, 1 if initial_policy["idle_lock_enabled"] else 0,
                 initial_policy["idle_timeout_minutes"], now_text),
            )
            for role_id in role_rows.values():
                conn.execute(
                    "INSERT INTO user_roles(user_id, role_id, assigned_at, assigned_by_user_id) VALUES(?, ?, ?, ?)",
                    (user_id, role_id, now_text, actor_user_id),
                )
            self._audit(
                conn, "user_created", actor_user_id, user_id,
                {"username": str(username).strip(), "roles": list(role_codes)}, now_text,
            )
        return user_id

    def update_user(self, actor_user_id, target_user_id, display_name, email="", phone=""):
        self._validate_actor_permission(actor_user_id, "users.edit")
        display_name = normalize_persian_display(display_name).strip()
        if not display_name:
            raise ValueError("نام نمایشی کاربر الزامی است.")
        if len(display_name) > 120:
            raise ValueError("نام نمایشی بیش از حد مجاز است.")
        email = str(email or "").strip()
        phone = str(phone or "").strip()
        now_text = self._timestamp()
        with self.database.transaction() as conn:
            self._require_permission(conn, actor_user_id, "users.edit")
            current = conn.execute("SELECT email, phone, email_verified_at, phone_verified_at, is_system_owner "
                                   "FROM users WHERE id = ?", (target_user_id,)).fetchone()
            if current is None:
                raise ValueError("کاربر موردنظر پیدا نشد.")
            if current["is_system_owner"] and actor_user_id != target_user_id and not self._is_system_owner(conn, actor_user_id):
                raise AuthorizationError("ویرایش مشخصات مدیر اصلی فقط توسط خود او یا مدیر اصلی مجاز است.")
            email_verified_at = None if email != current["email"] else current["email_verified_at"]
            phone_verified_at = None if phone != current["phone"] else current["phone_verified_at"]
            conn.execute(
                "UPDATE users SET display_name = ?, email = ?, phone = ?, email_verified_at = ?, "
                "phone_verified_at = ?, updated_at = ? WHERE id = ?",
                (display_name, email, phone, email_verified_at, phone_verified_at, now_text, target_user_id),
            )
            self._audit(conn, "user_profile_updated", actor_user_id, target_user_id,
                        {"changed_fields": ["display_name", "email", "phone"]}, now_text)

    def list_users(self, actor_user_id):
        self._validate_actor_permission(actor_user_id, "users.view")
        with self.database.read() as conn:
            self._require_permission(conn, actor_user_id, "users.view")
            rows = conn.execute(
                "SELECT u.id, u.username, u.display_name, u.status, u.is_system_owner, "
                "u.must_change_password, u.email, u.phone, u.created_at, u.last_login_at, "
                "GROUP_CONCAT(r.code, ',') AS role_codes "
                "FROM users u LEFT JOIN user_roles ur ON ur.user_id = u.id "
                "LEFT JOIN roles r ON r.id = ur.role_id "
                "GROUP BY u.id ORDER BY u.is_system_owner DESC, u.username_normalized"
            ).fetchall()
            result = []
            for row in rows:
                item = dict(row)
                item["roles"] = item.pop("role_codes").split(",") if item.get("role_codes") else []
                result.append(item)
            return result

    def list_roles(self, actor_user_id):
        self._validate_actor_permission(actor_user_id, "roles.view")
        with self.database.read() as conn:
            self._require_permission(conn, actor_user_id, "roles.view")
            rows = conn.execute("SELECT code, name, description, is_builtin FROM roles ORDER BY is_builtin DESC, name").fetchall()
            return [dict(row) for row in rows]

    def create_role(self, actor_user_id, code, name, description="", permission_codes=()):
        self._validate_actor_permission(actor_user_id, "roles.create")
        code = str(code or "").strip().lower()
        if not code or len(code) > 64 or not all(c.isalnum() or c in "_-" for c in code):
            raise ValueError("شناسه نقش نامعتبر است.")
        if code in ROLE_DEFINITIONS:
            raise ValueError("این شناسه برای نقش سیستمی رزرو شده است.")
        name = str(name or "").strip()
        if not name:
            raise ValueError("نام نقش الزامی است.")
        permission_codes = tuple(dict.fromkeys(str(x) for x in permission_codes))
        unknown = set(permission_codes) - set(PERMISSIONS.keys())
        if unknown:
            raise ValueError("مجوز ناشناخته: {0}".format(sorted(unknown)[0]))
        now_text = self._timestamp()
        role_id = self._new_id("role")
        with self.database.transaction() as conn:
            self._require_permission(conn, actor_user_id, "roles.create")
            conn.execute(
                "INSERT INTO roles(id, code, name, description, is_builtin, created_at, updated_at) VALUES(?, ?, ?, ?, 0, ?, ?)",
                (role_id, code, name, str(description or ""), now_text, now_text),
            )
            for permission_code in permission_codes:
                conn.execute(
                    "INSERT INTO role_permissions(role_id, permission_code, allowed, created_at) VALUES(?, ?, 1, ?)",
                    (role_id, permission_code, now_text),
                )
            self._audit(conn, "role_created", actor_user_id, None,
                        {"role_code": code, "permissions": list(permission_codes)}, now_text)
        return role_id

    def set_role_permissions(self, actor_user_id, role_code, permission_codes):
        self._validate_actor_permission(actor_user_id, "roles.edit")
        if role_code == "owner":
            raise AuthorizationError("مجوزهای مدیر اصلی قابل کاهش یا تغییر نیست.")
        permission_codes = tuple(dict.fromkeys(str(x) for x in permission_codes))
        unknown = set(permission_codes) - set(PERMISSIONS.keys())
        if unknown:
            raise ValueError("مجوز ناشناخته: {0}".format(sorted(unknown)[0]))
        now_text = self._timestamp()
        with self.database.transaction() as conn:
            self._require_permission(conn, actor_user_id, "roles.edit")
            role = conn.execute("SELECT id FROM roles WHERE code = ?", (role_code,)).fetchone()
            if role is None:
                raise ValueError("نقش موردنظر پیدا نشد.")
            conn.execute("DELETE FROM role_permissions WHERE role_id = ?", (role["id"],))
            for permission_code in permission_codes:
                conn.execute(
                    "INSERT INTO role_permissions(role_id, permission_code, allowed, created_at) VALUES(?, ?, 1, ?)",
                    (role["id"], permission_code, now_text),
                )
            conn.execute("UPDATE roles SET updated_at = ? WHERE id = ?", (now_text, role["id"]))
            self._audit(conn, "role_permissions_changed", actor_user_id, None,
                        {"role_code": role_code, "permissions": list(permission_codes)}, now_text)

    def delete_role(self, actor_user_id, role_code):
        self._validate_actor_permission(actor_user_id, "roles.delete")
        if role_code in ROLE_DEFINITIONS:
            raise AuthorizationError("نقش‌های سیستمی قابل حذف نیستند.")
        now_text = self._timestamp()
        with self.database.transaction() as conn:
            self._require_permission(conn, actor_user_id, "roles.delete")
            role = conn.execute("SELECT id, is_builtin FROM roles WHERE code = ?", (role_code,)).fetchone()
            if role is None:
                raise ValueError("نقش موردنظر پیدا نشد.")
            if role["is_builtin"]:
                raise AuthorizationError("نقش‌های سیستمی قابل حذف نیستند.")
            assigned = conn.execute("SELECT COUNT(*) FROM user_roles WHERE role_id = ?", (role["id"],)).fetchone()[0]
            if assigned:
                raise ValueError("ابتدا این نقش را از کاربران تخصیص‌یافته بردارید.")
            conn.execute("DELETE FROM roles WHERE id = ?", (role["id"],))
            self._audit(conn, "role_deleted", actor_user_id, None, {"role_code": role_code}, now_text)

    def assign_role(self, actor_user_id, target_user_id, role_code):
        self._validate_actor_permission(actor_user_id, "users.assign_roles")
        if role_code == "owner":
            raise AuthorizationError("نقش مدیر اصلی قابل تخصیص عادی نیست.")
        now_text = self._timestamp()
        with self.database.transaction() as conn:
            self._require_permission(conn, actor_user_id, "users.assign_roles")
            target = conn.execute("SELECT id, is_system_owner FROM users WHERE id = ?", (target_user_id,)).fetchone()
            role = conn.execute("SELECT id FROM roles WHERE code = ?", (role_code,)).fetchone()
            if target is None or role is None:
                raise ValueError("کاربر یا نقش موردنظر یافت نشد.")
            actor_is_owner = self._is_system_owner(conn, actor_user_id)
            if role_code == "manager" and not actor_is_owner:
                raise AuthorizationError("نقش مدیر مجموعه فقط توسط مدیر اصلی قابل تخصیص است.")
            actor_permissions = set(self._user_permission_codes(conn, actor_user_id))
            requested_permissions = set(row["permission_code"] for row in conn.execute(
                "SELECT permission_code FROM role_permissions WHERE role_id = ? AND allowed = 1", (role["id"],)
            ).fetchall())
            if not requested_permissions.issubset(actor_permissions):
                raise AuthorizationError("نمی‌توانید نقشی با دسترسی بالاتر از سطح دسترسی خودتان تخصیص دهید.")
            conn.execute(
                "INSERT OR IGNORE INTO user_roles(user_id, role_id, assigned_at, assigned_by_user_id) VALUES(?, ?, ?, ?)",
                (target_user_id, role["id"], now_text, actor_user_id),
            )
            self._audit(conn, "user_role_assigned", actor_user_id, target_user_id,
                        {"role_code": role_code}, now_text)

    def remove_role(self, actor_user_id, target_user_id, role_code):
        self._validate_actor_permission(actor_user_id, "users.assign_roles")
        if role_code == "owner":
            raise AuthorizationError("نقش مدیر اصلی قابل حذف از حساب مالک نیست.")
        now_text = self._timestamp()
        with self.database.transaction() as conn:
            self._require_permission(conn, actor_user_id, "users.assign_roles")
            role = conn.execute("SELECT id FROM roles WHERE code = ?", (role_code,)).fetchone()
            if role is None:
                raise ValueError("نقش موردنظر پیدا نشد.")
            conn.execute("DELETE FROM user_roles WHERE user_id = ? AND role_id = ?", (target_user_id, role["id"]))
            self._audit(conn, "user_role_removed", actor_user_id, target_user_id,
                        {"role_code": role_code}, now_text)

    def get_user_permission_settings(self, actor_user_id, target_user_id):
        """Return a user's explicit overrides and effective permissions for the access editor."""
        self._validate_actor_permission(actor_user_id, "users.manage_permissions")
        with self.database.read() as conn:
            self._require_permission(conn, actor_user_id, "users.manage_permissions")
            target = conn.execute(
                "SELECT id, is_system_owner, status FROM users WHERE id = ?", (target_user_id,)
            ).fetchone()
            if target is None:
                raise ValueError("کاربر موردنظر پیدا نشد.")
            overrides = conn.execute(
                "SELECT permission_code, effect FROM user_permission_overrides WHERE user_id = ?",
                (target_user_id,),
            ).fetchall()
            return {
                "is_system_owner": bool(target["is_system_owner"]),
                "status": target["status"],
                "overrides": {row["permission_code"]: row["effect"] for row in overrides},
                "effective_permissions": self._user_permission_codes(conn, target_user_id),
            }

    def set_user_permission_overrides(self, actor_user_id, target_user_id, overrides):
        """Atomically update a partial set of per-user permission overrides.

        Each value must be 'allow', 'deny', or None (inherit from assigned roles).
        A non-owner administrator cannot grant permissions they do not themselves have.
        """
        self._validate_actor_permission(actor_user_id, "users.manage_permissions")
        if not isinstance(overrides, dict):
            raise ValueError("ساختار دسترسی‌های ارسالی معتبر نیست.")
        normalized = {}
        for code, effect in overrides.items():
            code = str(code)
            if code not in PERMISSIONS:
                raise ValueError("مجوز ناشناخته است.")
            if effect not in (None, "allow", "deny"):
                raise ValueError("اثر مجوز باید مجاز، غیرمجاز یا مطابق نقش باشد.")
            normalized[code] = effect
        if not normalized:
            return
        now_text = self._timestamp()
        with self.database.transaction() as conn:
            self._require_permission(conn, actor_user_id, "users.manage_permissions")
            target = conn.execute(
                "SELECT id, is_system_owner FROM users WHERE id = ?", (target_user_id,)
            ).fetchone()
            if target is None:
                raise ValueError("کاربر موردنظر پیدا نشد.")
            if target["is_system_owner"]:
                raise AuthorizationError("سطح دسترسی مدیر اصلی قابل تغییر از این بخش نیست.")
            actor_permissions = set(self._user_permission_codes(conn, actor_user_id))
            elevated = {code for code, effect in normalized.items()
                        if effect == "allow" and code not in actor_permissions}
            if elevated:
                raise AuthorizationError("نمی‌توانید دسترسی بالاتر از سطح دسترسی خودتان واگذار کنید.")
            changed = {}
            for code, effect in normalized.items():
                previous = conn.execute(
                    "SELECT effect FROM user_permission_overrides WHERE user_id = ? AND permission_code = ?",
                    (target_user_id, code),
                ).fetchone()
                previous_effect = previous["effect"] if previous else None
                if previous_effect == effect:
                    continue
                if effect is None:
                    conn.execute(
                        "DELETE FROM user_permission_overrides WHERE user_id = ? AND permission_code = ?",
                        (target_user_id, code),
                    )
                else:
                    conn.execute(
                        "INSERT INTO user_permission_overrides(user_id, permission_code, effect, updated_at, updated_by_user_id) "
                        "VALUES(?, ?, ?, ?, ?) ON CONFLICT(user_id, permission_code) DO UPDATE SET "
                        "effect=excluded.effect, updated_at=excluded.updated_at, updated_by_user_id=excluded.updated_by_user_id",
                        (target_user_id, code, effect, now_text, actor_user_id),
                    )
                changed[code] = effect
            if changed:
                self._audit(conn, "user_permission_override_changed", actor_user_id, target_user_id,
                            {"changes": changed}, now_text)

    def set_user_permission_override(self, actor_user_id, target_user_id, permission_code, effect):
        """Compatibility wrapper for callers setting one explicit permission."""
        return self.set_user_permission_overrides(
            actor_user_id, target_user_id, {permission_code: effect}
        )

    def disable_user(self, actor_user_id, target_user_id):
        self._validate_actor_permission(actor_user_id, "users.disable")
        now_text = self._timestamp()
        with self.database.transaction() as conn:
            self._require_permission(conn, actor_user_id, "users.disable")
            target = conn.execute("SELECT is_system_owner, status FROM users WHERE id = ?", (target_user_id,)).fetchone()
            if target is None:
                raise ValueError("کاربر موردنظر پیدا نشد.")
            if target["is_system_owner"]:
                raise AuthorizationError("حساب مدیر اصلی از این مسیر قابل غیرفعال‌سازی نیست.")
            if actor_user_id == target_user_id:
                raise AuthorizationError("برای جلوگیری از قفل شدن سامانه، غیرفعال‌سازی حساب خودتان مجاز نیست.")
            conn.execute("UPDATE users SET status = 'disabled', updated_at = ? WHERE id = ?", (now_text, target_user_id))
            conn.execute("UPDATE user_sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL", (now_text, target_user_id))
            self._audit(conn, "user_disabled", actor_user_id, target_user_id, {}, now_text)

    def enable_user(self, actor_user_id, target_user_id):
        self._validate_actor_permission(actor_user_id, "users.edit")
        now_text = self._timestamp()
        with self.database.transaction() as conn:
            self._require_permission(conn, actor_user_id, "users.edit")
            target = conn.execute("SELECT is_system_owner FROM users WHERE id = ?", (target_user_id,)).fetchone()
            if target is None:
                raise ValueError("کاربر موردنظر پیدا نشد.")
            conn.execute("UPDATE users SET status = 'active', updated_at = ? WHERE id = ?", (now_text, target_user_id))
            self._audit(conn, "user_enabled", actor_user_id, target_user_id, {}, now_text)

    def can(self, user_id, permission_code):
        with self.database.read() as conn:
            return self._has_permission(conn, user_id, permission_code)

    @staticmethod
    def _is_system_owner(conn, user_id):
        user = conn.execute("SELECT is_system_owner FROM users WHERE id = ? AND status = 'active'", (user_id,)).fetchone()
        return bool(user and user["is_system_owner"])

    @staticmethod
    def _has_permission(conn, user_id, permission_code):
        if permission_code not in PERMISSIONS:
            return False
        user = conn.execute("SELECT status, is_system_owner FROM users WHERE id = ?", (user_id,)).fetchone()
        if user is None or user["status"] != "active":
            return False
        if user["is_system_owner"]:
            return True
        override = conn.execute(
            "SELECT effect FROM user_permission_overrides WHERE user_id = ? AND permission_code = ?",
            (user_id, permission_code),
        ).fetchone()
        if override is not None:
            return override["effect"] == "allow"
        row = conn.execute(
            "SELECT 1 FROM user_roles ur JOIN role_permissions rp ON rp.role_id = ur.role_id "
            "WHERE ur.user_id = ? AND rp.permission_code = ? AND rp.allowed = 1 LIMIT 1",
            (user_id, permission_code),
        ).fetchone()
        return row is not None

    def _validate_actor_permission(self, actor_user_id, permission_code):
        with self.database.read() as conn:
            self._require_permission(conn, actor_user_id, permission_code)

    @staticmethod
    def _require_permission(conn, actor_user_id, permission_code):
        if not IdentityService._has_permission(conn, actor_user_id, permission_code):
            raise AuthorizationError("شما مجوز انجام این عملیات را ندارید.")

    @staticmethod
    def _read_security_settings(conn, user_id=None):
        """Read a user's effective idle policy, falling back to legacy defaults."""
        if user_id:
            row = conn.execute(
                "SELECT idle_lock_enabled, idle_timeout_minutes FROM user_session_preferences WHERE user_id=?",
                (str(user_id),),
            ).fetchone()
            if row is not None:
                try:
                    idle_minutes = int(row["idle_timeout_minutes"])
                except (TypeError, ValueError):
                    idle_minutes = IdentityService.DEFAULT_IDLE_TIMEOUT_MINUTES
                idle_minutes = min(IdentityService.MAX_IDLE_TIMEOUT_MINUTES,
                                   max(IdentityService.MIN_IDLE_TIMEOUT_MINUTES, idle_minutes))
                return {
                    "session_hours": IdentityService.SESSION_HOURS,
                    "idle_lock_enabled": bool(row["idle_lock_enabled"]),
                    "idle_timeout_minutes": idle_minutes,
                }
        rows = conn.execute(
            "SELECT setting_key, setting_value FROM security_settings"
        ).fetchall()
        values = {row["setting_key"]: row["setting_value"] for row in rows}
        try:
            idle_minutes = int(values.get("idle_timeout_minutes", IdentityService.DEFAULT_IDLE_TIMEOUT_MINUTES))
        except (TypeError, ValueError):
            idle_minutes = IdentityService.DEFAULT_IDLE_TIMEOUT_MINUTES
        idle_minutes = min(
            IdentityService.MAX_IDLE_TIMEOUT_MINUTES,
            max(IdentityService.MIN_IDLE_TIMEOUT_MINUTES, idle_minutes),
        )
        return {
            "session_hours": IdentityService.SESSION_HOURS,
            "idle_lock_enabled": values.get("idle_lock_enabled", "1") == "1",
            "idle_timeout_minutes": idle_minutes,
        }

    def get_security_settings(self, actor_user_id):
        """Return legacy global security defaults to an authorized settings viewer."""
        self._validate_actor_permission(actor_user_id, "settings.view")
        with self.database.read() as conn:
            return self._read_security_settings(conn)

    def get_user_session_preferences(self, user_id):
        """Return the current user's own adjustable idle-lock preferences."""
        if not user_id:
            raise ValueError("شناسه کاربر برای خواندن تنظیمات نشست الزامی است.")
        with self.database.read() as conn:
            active = conn.execute("SELECT 1 FROM users WHERE id=? AND status='active'", (str(user_id),)).fetchone()
            if active is None:
                raise AuthenticationError("حساب کاربری فعال نیست.")
            return self._read_security_settings(conn, user_id)

    def update_user_session_preferences(self, user_id, idle_lock_enabled=None,
                                        idle_timeout_minutes=None):
        """Save the signed-in user's own session preferences; no admin permission is required."""
        if not user_id:
            raise ValueError("شناسه کاربر برای ذخیره تنظیمات نشست الزامی است.")
        if idle_lock_enabled is None and idle_timeout_minutes is None:
            raise ValueError("حداقل یک تنظیم باید برای تغییر مشخص شود.")
        if idle_lock_enabled is not None and not isinstance(idle_lock_enabled, bool):
            raise ValueError("وضعیت قفل خودکار باید روشن یا خاموش باشد.")
        if idle_timeout_minutes is not None:
            if isinstance(idle_timeout_minutes, bool):
                raise ValueError("زمان قفل خودکار باید عدد صحیح باشد.")
            try:
                idle_timeout_minutes = int(idle_timeout_minutes)
            except (TypeError, ValueError):
                raise ValueError("زمان قفل خودکار باید عدد صحیح باشد.")
            if not (self.MIN_IDLE_TIMEOUT_MINUTES <= idle_timeout_minutes <= self.MAX_IDLE_TIMEOUT_MINUTES):
                raise ValueError("زمان قفل خودکار باید بین ۱ تا ۱۲۰ دقیقه باشد.")
        now_text = self._timestamp()
        with self.database.transaction() as conn:
            active = conn.execute("SELECT 1 FROM users WHERE id=? AND status='active'", (str(user_id),)).fetchone()
            if active is None:
                raise AuthenticationError("حساب کاربری فعال نیست.")
            current = self._read_security_settings(conn, user_id)
            enabled = current["idle_lock_enabled"] if idle_lock_enabled is None else idle_lock_enabled
            timeout = current["idle_timeout_minutes"] if idle_timeout_minutes is None else idle_timeout_minutes
            conn.execute(
                "INSERT INTO user_session_preferences(user_id,idle_lock_enabled,idle_timeout_minutes,updated_at) "
                "VALUES(?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET "
                "idle_lock_enabled=excluded.idle_lock_enabled, "
                "idle_timeout_minutes=excluded.idle_timeout_minutes, updated_at=excluded.updated_at",
                (str(user_id), 1 if enabled else 0, timeout, now_text),
            )
            self._audit(conn, "user_session_preferences_updated", str(user_id), str(user_id),
                        {"idle_lock_enabled": bool(enabled), "idle_timeout_minutes": timeout}, now_text)
            return self._read_security_settings(conn, user_id)

    def _verify_biometric_settings_password(self, user_id, current_password):
        """Re-authenticate before enabling or removing a local authenticator."""
        now = self.now_utc()
        now_text = self._timestamp(now)
        failure_message = None
        result = None
        with self.database.transaction() as conn:
            user = conn.execute(
                "SELECT id, username, username_normalized, display_name, password_hash, status, must_change_password "
                "FROM users WHERE id=?", (str(user_id),),
            ).fetchone()
            if user is None or user["status"] != "active":
                raise AuthenticationError("حساب کاربری فعال نیست.")
            normalized = user["username_normalized"]
            throttle = conn.execute(
                "SELECT locked_until FROM login_throttles WHERE username_normalized=?", (normalized,)
            ).fetchone()
            if throttle and throttle["locked_until"] and throttle["locked_until"] > now_text:
                raise AuthenticationError("حساب موقتاً قفل شده است؛ بعداً دوباره تلاش کنید.")
            password_ok = verify_password(
                current_password if isinstance(current_password, str) else "",
                user["password_hash"],
            )
            if not password_ok:
                self._register_login_failure(conn, normalized, now, now_text)
                self._record_login_attempt(conn, normalized, user["id"], False, "",
                                           "biometric_settings_reauth_failed", now_text)
                self._audit(conn, "biometric_settings_reauth_failed", None, user["id"],
                            {"reason": "invalid_password"}, now_text)
                failure_message = "رمز عبور فعلی صحیح نیست؛ تنظیمات بیومتریک تغییر نکرد."
            elif bool(user["must_change_password"]):
                failure_message = "ابتدا باید رمز عبور موقت خود را تغییر دهید؛ سپس ورود بیومتریک را فعال کنید."
            else:
                conn.execute(
                    "INSERT INTO login_throttles(username_normalized,window_started_at,failure_count,locked_until) "
                    "VALUES(?,?,0,NULL) ON CONFLICT(username_normalized) DO UPDATE SET "
                    "window_started_at=excluded.window_started_at,failure_count=0,locked_until=NULL",
                    (normalized, now_text),
                )
                self._audit(conn, "biometric_settings_reauthenticated", str(user_id), str(user_id),
                            {"action": "manage_biometric"}, now_text)
                result = {"id": user["id"], "username": user["username"],
                          "display_name": user["display_name"]}
        if failure_message:
            raise AuthenticationError(failure_message)
        return result

    @staticmethod
    def _validate_biometric_method(method):
        method = str(method or "").strip().lower()
        if method not in ("fingerprint", "windows_hello"):
            raise ValueError("روش بیومتریک انتخاب‌شده معتبر نیست.")
        return method

    def get_biometric_status(self, user_id):
        """Return enrollment state for this Windows account and this device only."""
        from . import windows_biometrics
        if not user_id:
            raise ValueError("شناسه کاربر الزامی است.")
        capabilities = windows_biometrics.system_capabilities()
        result = {
            "supported": bool(capabilities.get("windows")),
            "fingerprint_available": bool(capabilities.get("fingerprint")),
            "fingerprint_enrolled_in_windows": False,
            "windows_hello_available": bool(capabilities.get("windows_hello")),
            "fingerprint_enabled": False,
            "windows_hello_enabled": False,
            "bound_to_current_windows_user": False,
            "message": "",
        }
        if not capabilities.get("windows"):
            result["message"] = "ورود بیومتریک فقط روی ویندوز قابل استفاده است."
            return result
        try:
            context = windows_biometrics.current_windows_context()
        except windows_biometrics.BiometricUnavailable as exc:
            result["message"] = str(exc)
            return result
        if capabilities.get("fingerprint"):
            try:
                result["fingerprint_enrolled_in_windows"] = bool(
                    windows_biometrics.fingerprint_is_enrolled(context["windows_sid_bytes"])
                )
            except windows_biometrics.BiometricUnavailable:
                result["fingerprint_enrolled_in_windows"] = False
        with self.database.read() as conn:
            row = conn.execute(
                "SELECT fingerprint_enabled,hello_credential_id,revoked_at FROM user_biometric_bindings "
                "WHERE user_id=? AND windows_sid=? AND device_fingerprint=? AND revoked_at IS NULL",
                (str(user_id), context["windows_sid"], context["device_fingerprint"]),
            ).fetchone()
        if row:
            result["bound_to_current_windows_user"] = True
            result["fingerprint_enabled"] = bool(row["fingerprint_enabled"] and capabilities.get("fingerprint"))
            result["windows_hello_enabled"] = bool(row["hello_credential_id"] and capabilities.get("windows_hello"))
        if not result["fingerprint_available"] and not result["windows_hello_available"]:
            result["message"] = "در این نسخه یا پیکربندی ویندوز، سرویس بیومتریک قابل استفاده نیست."
        return result

    def get_biometric_methods_for_login(self, username):
        """List available enrolled methods without exposing credential material."""
        from . import windows_biometrics
        if not username:
            return {"fingerprint": False, "windows_hello": False}
        try:
            normalized = self.normalize_username(username)
            context = windows_biometrics.current_windows_context()
            capabilities = windows_biometrics.system_capabilities()
        except (ValueError, windows_biometrics.BiometricUnavailable):
            return {"fingerprint": False, "windows_hello": False}
        with self.database.read() as conn:
            row = conn.execute(
                "SELECT b.fingerprint_enabled,b.hello_credential_id FROM user_biometric_bindings b "
                "JOIN users u ON u.id=b.user_id WHERE u.username_normalized=? AND u.status='active' "
                "AND b.windows_sid=? AND b.device_fingerprint=? AND b.revoked_at IS NULL",
                (normalized, context["windows_sid"], context["device_fingerprint"]),
            ).fetchone()
        fingerprint_ready = False
        if row and row["fingerprint_enabled"] and capabilities.get("fingerprint"):
            try:
                fingerprint_ready = bool(
                    windows_biometrics.fingerprint_is_enrolled(context["windows_sid_bytes"])
                )
            except windows_biometrics.BiometricUnavailable:
                fingerprint_ready = False
        return {
            "fingerprint": fingerprint_ready,
            "windows_hello": bool(row and row["hello_credential_id"] and capabilities.get("windows_hello")),
        }

    def enroll_biometric(self, user_id, current_password, method, hwnd=None):
        """Enroll a Windows-managed authenticator after password re-authentication."""
        from . import windows_biometrics
        method = self._validate_biometric_method(method)
        user = self._verify_biometric_settings_password(user_id, current_password)
        context = windows_biometrics.current_windows_context()
        with self.database.read() as conn:
            active_other = conn.execute(
                "SELECT user_id FROM user_biometric_bindings WHERE windows_sid=? AND device_fingerprint=? "
                "AND revoked_at IS NULL AND user_id<>? LIMIT 1",
                (context["windows_sid"], context["device_fingerprint"], str(user_id)),
            ).fetchone()
        if active_other:
            raise AuthenticationError(
                "این حساب ویندوز و این دستگاه قبلاً به حساب دیگری در رسم کاسبی متصل شده است."
            )
        credential = None
        if method == "fingerprint":
            if not windows_biometrics.fingerprint_is_enrolled(context["windows_sid_bytes"]):
                raise windows_biometrics.BiometricUnavailable(
                    "ابتدا در تنظیمات Windows، برای همین حساب کاربری اثر انگشت ثبت کنید."
                )
            windows_biometrics.verify_fingerprint(hwnd)
        else:
            credential = windows_biometrics.create_windows_hello_credential(
                str(user_id), user["username"], user["display_name"], hwnd=hwnd,
            )
        now_text = self._timestamp()
        try:
            with self.database.transaction() as conn:
                active_other = conn.execute(
                    "SELECT user_id FROM user_biometric_bindings WHERE windows_sid=? AND device_fingerprint=? "
                    "AND revoked_at IS NULL AND user_id<>? LIMIT 1",
                    (context["windows_sid"], context["device_fingerprint"], str(user_id)),
                ).fetchone()
                if active_other:
                    raise AuthenticationError(
                        "این حساب ویندوز و این دستگاه قبلاً به حساب دیگری در رسم کاسبی متصل شده است."
                    )
                row = conn.execute(
                    "SELECT id,fingerprint_enabled,hello_credential_id,hello_public_key,hello_sign_count,revoked_at "
                    "FROM user_biometric_bindings WHERE user_id=? AND windows_sid=? AND device_fingerprint=?",
                    (str(user_id), context["windows_sid"], context["device_fingerprint"]),
                ).fetchone()
                if row and row["revoked_at"] is None:
                    fingerprint_enabled = bool(row["fingerprint_enabled"])
                    hello_id = row["hello_credential_id"]
                    hello_key = row["hello_public_key"]
                    hello_counter = int(row["hello_sign_count"] or 0)
                else:
                    fingerprint_enabled = False
                    hello_id = hello_key = None
                    hello_counter = 0
                if method == "fingerprint":
                    fingerprint_enabled = True
                else:
                    hello_id = credential["credential_id"]
                    hello_key = credential["public_key"]
                    hello_counter = int(credential.get("sign_count", 0))
                binding_id = row["id"] if row else self._new_id("bio")
                conn.execute(
                    "INSERT INTO user_biometric_bindings(" 
                    "id,user_id,windows_sid,device_fingerprint,fingerprint_enabled,hello_credential_id," 
                    "hello_public_key,hello_sign_count,created_at,updated_at,last_used_at,revoked_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,NULL,NULL) ON CONFLICT(user_id,windows_sid,device_fingerprint) "
                    "DO UPDATE SET fingerprint_enabled=excluded.fingerprint_enabled," 
                    "hello_credential_id=excluded.hello_credential_id,hello_public_key=excluded.hello_public_key," 
                    "hello_sign_count=excluded.hello_sign_count,updated_at=excluded.updated_at,revoked_at=NULL",
                    (binding_id, str(user_id), context["windows_sid"], context["device_fingerprint"],
                     1 if fingerprint_enabled else 0, hello_id, hello_key, hello_counter, now_text, now_text),
                )
                self._audit(conn, "biometric_method_enrolled", str(user_id), str(user_id),
                            {"method": method, "device_binding": context["device_fingerprint"][:12]}, now_text)
        except Exception:
            # The Windows Hello private key remains protected by Windows. If the
            # DB binding fails, the unlinked platform credential cannot sign in.
            raise
        return self.get_biometric_status(user_id)

    def revoke_biometric(self, user_id, current_password, method):
        """Remove this method's app binding; Windows-managed private keys stay local."""
        from . import windows_biometrics
        method = self._validate_biometric_method(method)
        self._verify_biometric_settings_password(user_id, current_password)
        context = windows_biometrics.current_windows_context()
        now_text = self._timestamp()
        with self.database.transaction() as conn:
            row = conn.execute(
                "SELECT fingerprint_enabled,hello_credential_id FROM user_biometric_bindings "
                "WHERE user_id=? AND windows_sid=? AND device_fingerprint=? AND revoked_at IS NULL",
                (str(user_id), context["windows_sid"], context["device_fingerprint"]),
            ).fetchone()
            if row is None:
                raise ValueError("برای این حساب و دستگاه، روش بیومتریکی فعالی ثبت نشده است.")
            if method == "fingerprint":
                conn.execute(
                    "UPDATE user_biometric_bindings SET fingerprint_enabled=0,updated_at=? "
                    "WHERE user_id=? AND windows_sid=? AND device_fingerprint=?",
                    (now_text, str(user_id), context["windows_sid"], context["device_fingerprint"]),
                )
            else:
                conn.execute(
                    "UPDATE user_biometric_bindings SET hello_credential_id=NULL,hello_public_key=NULL," 
                    "hello_sign_count=0,updated_at=? WHERE user_id=? AND windows_sid=? AND device_fingerprint=?",
                    (now_text, str(user_id), context["windows_sid"], context["device_fingerprint"]),
                )
            remaining = conn.execute(
                "SELECT fingerprint_enabled,hello_credential_id FROM user_biometric_bindings "
                "WHERE user_id=? AND windows_sid=? AND device_fingerprint=?",
                (str(user_id), context["windows_sid"], context["device_fingerprint"]),
            ).fetchone()
            if not remaining or (not remaining["fingerprint_enabled"] and not remaining["hello_credential_id"]):
                conn.execute(
                    "UPDATE user_biometric_bindings SET revoked_at=?,updated_at=? WHERE user_id=? "
                    "AND windows_sid=? AND device_fingerprint=?",
                    (now_text, now_text, str(user_id), context["windows_sid"], context["device_fingerprint"]),
                )
            self._audit(conn, "biometric_method_revoked", str(user_id), str(user_id),
                        {"method": method, "device_binding": context["device_fingerprint"][:12]}, now_text)
        return self.get_biometric_status(user_id)

    def authenticate_biometric(self, username, method, device_id="", hwnd=None, now=None):
        """Create a normal application session only after Windows verifies a bound factor."""
        from . import windows_biometrics
        method = self._validate_biometric_method(method)
        normalized = self.normalize_username(username)
        context = windows_biometrics.current_windows_context()
        now = now or self.now_utc()
        now_text = self._timestamp(now)
        with self.database.read() as conn:
            user = conn.execute(
                "SELECT id,username,display_name,password_hash,status,must_change_password "
                "FROM users WHERE username_normalized=?", (normalized,),
            ).fetchone()
            if user is None or user["status"] != "active":
                raise AuthenticationError("نام کاربری یا حساب کاربری در دسترس نیست.")
            binding = conn.execute(
                "SELECT fingerprint_enabled,hello_credential_id,hello_public_key,hello_sign_count "
                "FROM user_biometric_bindings WHERE user_id=? AND windows_sid=? "
                "AND device_fingerprint=? AND revoked_at IS NULL",
                (user["id"], context["windows_sid"], context["device_fingerprint"]),
            ).fetchone()
            throttle = conn.execute(
                "SELECT locked_until FROM login_throttles WHERE username_normalized=?", (normalized,)
            ).fetchone()
        if throttle and throttle["locked_until"] and throttle["locked_until"] > now_text:
            raise AuthenticationError("حساب موقتاً قفل شده است؛ بعداً دوباره تلاش کنید.")
        if not binding or (method == "fingerprint" and not binding["fingerprint_enabled"]) or (
            method == "windows_hello" and not binding["hello_credential_id"]
        ):
            raise AuthenticationError("این روش ورود برای این حساب روی این رایانه فعال نشده است.")
        new_counter = None
        try:
            if method == "fingerprint":
                windows_biometrics.verify_fingerprint(hwnd)
            else:
                challenge = secrets.token_bytes(32)
                new_counter = windows_biometrics.verify_windows_hello_credential(
                    binding["hello_credential_id"], binding["hello_public_key"], challenge,
                    sign_count=binding["hello_sign_count"], hwnd=hwnd,
                )
        except (windows_biometrics.BiometricUnavailable,
                windows_biometrics.BiometricVerificationFailed) as exc:
            with self.database.transaction() as conn:
                self._record_login_attempt(conn, normalized, user["id"], False, device_id,
                                           "biometric_verification_failed", now_text)
                self._audit(conn, "biometric_login_failed", None, user["id"],
                            {"method": method, "reason": str(exc)[:160]}, now_text)
            raise AuthenticationError(str(exc))
        with self.database.transaction() as conn:
            user = conn.execute(
                "SELECT id,username,display_name,status,must_change_password FROM users WHERE id=?",
                (user["id"],),
            ).fetchone()
            if user is None or user["status"] != "active":
                raise AuthenticationError("حساب کاربری در زمان ورود غیرفعال یا حذف شد.")
            current_binding = conn.execute(
                "SELECT id,fingerprint_enabled,hello_credential_id FROM user_biometric_bindings "
                "WHERE user_id=? AND windows_sid=? AND device_fingerprint=? AND revoked_at IS NULL",
                (user["id"], context["windows_sid"], context["device_fingerprint"]),
            ).fetchone()
            if current_binding is None:
                raise AuthenticationError("پیوند بیومتریک در زمان ورود غیرفعال شد.")
            if method == "fingerprint" and not current_binding["fingerprint_enabled"]:
                raise AuthenticationError("ورود با اثر انگشت در حین تأیید غیرفعال شده است.")
            if method == "windows_hello" and current_binding["hello_credential_id"] != binding["hello_credential_id"]:
                raise AuthenticationError("اعتبارنامه Windows Hello در حین ورود تغییر کرده است.")
            throttle = conn.execute(
                "SELECT locked_until FROM login_throttles WHERE username_normalized=?", (normalized,)
            ).fetchone()
            if throttle and throttle["locked_until"] and throttle["locked_until"] > now_text:
                raise AuthenticationError("حساب موقتاً قفل شده است؛ بعداً دوباره تلاش کنید.")
            conn.execute(
                "INSERT INTO login_throttles(username_normalized,window_started_at,failure_count,locked_until) "
                "VALUES(?,?,0,NULL) ON CONFLICT(username_normalized) DO UPDATE SET "
                "window_started_at=excluded.window_started_at,failure_count=0,locked_until=NULL",
                (normalized, now_text),
            )
            if method == "windows_hello":
                conn.execute(
                    "UPDATE user_biometric_bindings SET hello_sign_count=?,last_used_at=?,updated_at=? WHERE id=?",
                    (int(new_counter or 0), now_text, now_text, current_binding["id"]),
                )
            else:
                conn.execute(
                    "UPDATE user_biometric_bindings SET last_used_at=?,updated_at=? WHERE id=?",
                    (now_text, now_text, current_binding["id"]),
                )
            conn.execute("UPDATE users SET last_login_at=?,updated_at=? WHERE id=?",
                         (now_text, now_text, user["id"]))
            raw_token = secrets.token_urlsafe(32)
            token_hash = hashlib.sha256(raw_token.encode("ascii")).hexdigest()
            session_id = self._new_id("ses")
            expires_at = self._timestamp(now + timedelta(hours=self.SESSION_HOURS))
            conn.execute(
                "INSERT INTO user_sessions(id,user_id,token_hash,device_id,created_at,last_seen_at,expires_at,revoked_at) "
                "VALUES(?,?,?,?,?,?,?,NULL)",
                (session_id, user["id"], token_hash, str(device_id or ""), now_text, now_text, expires_at),
            )
            self._record_login_attempt(conn, normalized, user["id"], True, device_id,
                                       "biometric_" + method, now_text)
            self._audit(conn, "login_succeeded", user["id"], user["id"],
                        {"device_id": str(device_id or ""), "auth_method": "biometric_" + method}, now_text)
            permissions = self._user_permission_codes(conn, user["id"])
            return {
                "session_id": session_id, "session_token": raw_token,
                "user_id": user["id"], "username": user["username"],
                "display_name": user["display_name"],
                "must_change_password": bool(user["must_change_password"]),
                "permissions": permissions, "expires_at": expires_at,
                "auth_method": "biometric_" + method,
            }

    def get_runtime_session_policy(self, user_id=None):
        """Return the signed-in user's effective session policy for the app shell."""
        with self.database.read() as conn:
            return self._read_security_settings(conn, user_id)

    def update_security_settings(self, actor_user_id, idle_lock_enabled=None,
                                 idle_timeout_minutes=None):
        """Update idle-lock settings; manager/owner access is controlled by settings.manage."""
        if idle_lock_enabled is None and idle_timeout_minutes is None:
            raise ValueError("حداقل یک تنظیم باید برای تغییر مشخص شود.")
        if idle_lock_enabled is not None and not isinstance(idle_lock_enabled, bool):
            raise ValueError("وضعیت قفل خودکار باید روشن یا خاموش باشد.")
        if idle_timeout_minutes is not None:
            if isinstance(idle_timeout_minutes, bool):
                raise ValueError("زمان قفل خودکار باید عدد صحیح باشد.")
            try:
                idle_timeout_minutes = int(idle_timeout_minutes)
            except (TypeError, ValueError):
                raise ValueError("زمان قفل خودکار باید عدد صحیح باشد.")
            if not (self.MIN_IDLE_TIMEOUT_MINUTES <= idle_timeout_minutes <= self.MAX_IDLE_TIMEOUT_MINUTES):
                raise ValueError("زمان قفل خودکار باید بین ۱ تا ۱۲۰ دقیقه باشد.")
        now_text = self._timestamp()
        changed = {}
        with self.database.transaction() as conn:
            self._require_permission(conn, actor_user_id, "settings.manage")
            if idle_lock_enabled is not None:
                value = "1" if idle_lock_enabled else "0"
                conn.execute(
                    "INSERT INTO security_settings(setting_key, setting_value, updated_at, updated_by_user_id) "
                    "VALUES('idle_lock_enabled', ?, ?, ?) ON CONFLICT(setting_key) DO UPDATE SET "
                    "setting_value=excluded.setting_value, updated_at=excluded.updated_at, "
                    "updated_by_user_id=excluded.updated_by_user_id",
                    (value, now_text, actor_user_id),
                )
                changed["idle_lock_enabled"] = bool(idle_lock_enabled)
            if idle_timeout_minutes is not None:
                value = str(idle_timeout_minutes)
                conn.execute(
                    "INSERT INTO security_settings(setting_key, setting_value, updated_at, updated_by_user_id) "
                    "VALUES('idle_timeout_minutes', ?, ?, ?) ON CONFLICT(setting_key) DO UPDATE SET "
                    "setting_value=excluded.setting_value, updated_at=excluded.updated_at, "
                    "updated_by_user_id=excluded.updated_by_user_id",
                    (value, now_text, actor_user_id),
                )
                changed["idle_timeout_minutes"] = idle_timeout_minutes
            # Keep the caller's own effective preference aligned with the
            # legacy administrative API. Other users' personal choices remain
            # untouched; the legacy key continues to serve as a default only.
            actor_policy = self._read_security_settings(conn, actor_user_id)
            actor_enabled = changed.get("idle_lock_enabled", actor_policy["idle_lock_enabled"])
            actor_timeout = changed.get("idle_timeout_minutes", actor_policy["idle_timeout_minutes"])
            conn.execute(
                "INSERT INTO user_session_preferences(user_id,idle_lock_enabled,idle_timeout_minutes,updated_at) "
                "VALUES(?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET "
                "idle_lock_enabled=excluded.idle_lock_enabled, idle_timeout_minutes=excluded.idle_timeout_minutes, "
                "updated_at=excluded.updated_at",
                (str(actor_user_id), 1 if actor_enabled else 0, int(actor_timeout), now_text),
            )
            self._audit(conn, "security_settings_updated", actor_user_id, actor_user_id,
                        {"changed": changed}, now_text)
            return self._read_security_settings(conn)

    @staticmethod
    def _parse_timestamp(value):
        try:
            return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)

    def authenticate(self, username, password, device_id="", now=None):
        normalized = self.normalize_username(username)
        now = now or self.now_utc()
        now_text = self._timestamp(now)
        error = None
        result = None
        with self.database.transaction() as conn:
            throttle = conn.execute(
                "SELECT window_started_at, failure_count, locked_until FROM login_throttles WHERE username_normalized = ?",
                (normalized,),
            ).fetchone()
            if throttle and throttle["locked_until"] and throttle["locked_until"] > now_text:
                error = "نام کاربری یا رمز عبور صحیح نیست، یا حساب در دسترس نیست. کمی بعد دوباره تلاش کنید."
                user = conn.execute("SELECT id FROM users WHERE username_normalized = ?", (normalized,)).fetchone()
                self._record_login_attempt(conn, normalized, user["id"] if user else None,
                                           False, device_id, "temporarily_locked", now_text)
                self._audit(conn, "login_blocked", None, user["id"] if user else None,
                            {"reason": "temporary_lock"}, now_text)
            else:
                user = conn.execute(
                    "SELECT id, username, display_name, password_hash, status, must_change_password "
                    "FROM users WHERE username_normalized = ?", (normalized,),
                ).fetchone()
                hash_to_check = user["password_hash"] if user else self._dummy_hash
                password_ok = verify_password(password if isinstance(password, str) else "", hash_to_check)
                if user is None or not password_ok or user["status"] != "active":
                    self._register_login_failure(conn, normalized, now, now_text)
                    self._record_login_attempt(conn, normalized, user["id"] if user else None,
                                               False, device_id, "invalid_credentials", now_text)
                    self._audit(conn, "login_failed", None, user["id"] if user else None,
                                {"reason": "invalid_credentials"}, now_text)
                    error = "نام کاربری یا رمز عبور صحیح نیست، یا حساب غیرفعال است."
                else:
                    conn.execute(
                        "INSERT INTO login_throttles(username_normalized, window_started_at, failure_count, locked_until) "
                        "VALUES(?, ?, 0, NULL) ON CONFLICT(username_normalized) DO UPDATE SET "
                        "window_started_at=excluded.window_started_at, failure_count=0, locked_until=NULL",
                        (normalized, now_text),
                    )
                    conn.execute("UPDATE users SET last_login_at = ?, updated_at = ? WHERE id = ?",
                                 (now_text, now_text, user["id"]))
                    raw_token = secrets.token_urlsafe(32)
                    token_hash = hashlib.sha256(raw_token.encode("ascii")).hexdigest()
                    session_id = self._new_id("ses")
                    expires_at = self._timestamp(now + timedelta(hours=self.SESSION_HOURS))
                    conn.execute(
                        "INSERT INTO user_sessions(id, user_id, token_hash, device_id, created_at, last_seen_at, expires_at, revoked_at) "
                        "VALUES(?, ?, ?, ?, ?, ?, ?, NULL)",
                        (session_id, user["id"], token_hash, str(device_id or ""), now_text, now_text, expires_at),
                    )
                    self._record_login_attempt(conn, normalized, user["id"], True, device_id, "", now_text)
                    self._audit(conn, "login_succeeded", user["id"], user["id"],
                                {"device_id": str(device_id or "")}, now_text)
                    permissions = self._user_permission_codes(conn, user["id"])
                    result = {
                        "session_id": session_id,
                        "session_token": raw_token,
                        "user_id": user["id"],
                        "username": user["username"],
                        "display_name": user["display_name"],
                        "must_change_password": bool(user["must_change_password"]),
                        "permissions": permissions,
                        "expires_at": expires_at,
                    }
        if error:
            raise AuthenticationError(error)
        return result

    def _register_login_failure(self, conn, normalized, now, now_text):
        row = conn.execute(
            "SELECT window_started_at, failure_count FROM login_throttles WHERE username_normalized = ?",
            (normalized,),
        ).fetchone()
        if row is None:
            window_start = now
            failures = 1
        else:
            try:
                started = datetime.strptime(row["window_started_at"], "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)
            except ValueError:
                started = now - timedelta(minutes=self.LOGIN_WINDOW_MINUTES + 1)
            if now - started > timedelta(minutes=self.LOGIN_WINDOW_MINUTES):
                window_start = now
                failures = 1
            else:
                window_start = started
                failures = int(row["failure_count"]) + 1
        locked_until = None
        if failures >= self.MAX_FAILED_LOGINS:
            locked_until = self._timestamp(now + timedelta(minutes=self.LOGIN_LOCK_MINUTES))
        conn.execute(
            "INSERT INTO login_throttles(username_normalized, window_started_at, failure_count, locked_until) "
            "VALUES(?, ?, ?, ?) ON CONFLICT(username_normalized) DO UPDATE SET "
            "window_started_at=excluded.window_started_at, failure_count=excluded.failure_count, locked_until=excluded.locked_until",
            (normalized, self._timestamp(window_start), failures, locked_until),
        )

    @staticmethod
    def _record_login_attempt(conn, normalized, user_id, succeeded, device_id, failure_code, now_text):
        conn.execute(
            "INSERT INTO login_attempts(id, user_id, username_normalized, attempted_at, succeeded, device_id, failure_code) "
            "VALUES(?, ?, ?, ?, ?, ?, ?)",
            (IdentityService._new_id("login"), user_id, normalized, now_text,
             1 if succeeded else 0, str(device_id or ""), failure_code),
        )

    @staticmethod
    def _user_permission_codes(conn, user_id):
        rows = conn.execute(
            "SELECT DISTINCT rp.permission_code FROM user_roles ur "
            "JOIN role_permissions rp ON rp.role_id = ur.role_id "
            "WHERE ur.user_id = ? AND rp.allowed = 1",
            (user_id,),
        ).fetchall()
        allowed = set(row["permission_code"] for row in rows)
        overrides = conn.execute(
            "SELECT permission_code, effect FROM user_permission_overrides WHERE user_id = ?",
            (user_id,),
        ).fetchall()
        for row in overrides:
            if row["effect"] == "allow":
                allowed.add(row["permission_code"])
            else:
                allowed.discard(row["permission_code"])
        user = conn.execute("SELECT is_system_owner FROM users WHERE id = ?", (user_id,)).fetchone()
        if user and user["is_system_owner"]:
            allowed = set(PERMISSIONS.keys())
        return sorted(allowed)

    def logout(self, session_token):
        if not session_token:
            return False
        token_hash = hashlib.sha256(str(session_token).encode("ascii")).hexdigest()
        now_text = self._timestamp()
        with self.database.transaction() as conn:
            row = conn.execute("SELECT id, user_id FROM user_sessions WHERE token_hash = ? AND revoked_at IS NULL", (token_hash,)).fetchone()
            if row is None:
                return False
            conn.execute("UPDATE user_sessions SET revoked_at = ? WHERE id = ?", (now_text, row["id"]))
            self._audit(conn, "logout", row["user_id"], row["user_id"], {}, now_text)
            return True

    def resolve_session(self, session_token, now=None):
        """Resolve a session; return a locked state after configured inactivity.

        The caller should invoke this on meaningful user interaction, not on a
        tight timer, so background polling does not keep an idle session alive.
        """
        if not session_token:
            return None
        now_value = now or self.now_utc()
        if now_value.tzinfo is None:
            now_value = now_value.replace(tzinfo=timezone.utc)
        else:
            now_value = now_value.astimezone(timezone.utc)
        now_text = self._timestamp(now_value)
        token_hash = hashlib.sha256(str(session_token).encode("ascii")).hexdigest()
        with self.database.transaction() as conn:
            row = conn.execute(
                "SELECT s.id AS session_id, s.user_id, s.expires_at, s.last_seen_at, "
                "u.username, u.display_name, u.status, u.must_change_password "
                "FROM user_sessions s JOIN users u ON u.id = s.user_id "
                "WHERE s.token_hash = ? AND s.revoked_at IS NULL",
                (token_hash,),
            ).fetchone()
            if row is None or row["status"] != "active" or row["expires_at"] <= now_text:
                if row is not None:
                    conn.execute("UPDATE user_sessions SET revoked_at = ? WHERE id = ?", (now_text, row["session_id"]))
                    self._audit(conn, "session_expired_or_invalidated", row["user_id"], row["user_id"], {}, now_text)
                return None
            settings = self._read_security_settings(conn, row["user_id"])
            last_seen = self._parse_timestamp(row["last_seen_at"])
            idle_elapsed = now_value.astimezone(timezone.utc) - last_seen
            if settings["idle_lock_enabled"] and idle_elapsed >= timedelta(minutes=settings["idle_timeout_minutes"]):
                return {
                    "session_id": row["session_id"], "user_id": row["user_id"],
                    "username": row["username"], "display_name": row["display_name"],
                    "must_change_password": bool(row["must_change_password"]),
                    "permissions": [], "is_system_owner": self._is_system_owner(conn, row["user_id"]), "is_locked": True, "lock_reason": "idle_timeout",
                    "expires_at": row["expires_at"],
                }
            conn.execute("UPDATE user_sessions SET last_seen_at = ? WHERE id = ?", (now_text, row["session_id"]))
            return {
                "session_id": row["session_id"], "user_id": row["user_id"],
                "username": row["username"], "display_name": row["display_name"],
                "must_change_password": bool(row["must_change_password"]),
                "permissions": self._user_permission_codes(conn, row["user_id"]),
                "is_system_owner": self._is_system_owner(conn, row["user_id"]),
                "is_locked": False, "expires_at": row["expires_at"],
            }

    def unlock_session(self, session_token, password, device_id="", now=None):
        """Unlock an idle-locked session after checking the account password."""
        if not session_token:
            raise AuthenticationError("نشست معتبر نیست؛ دوباره وارد شوید.")
        now_value = now or self.now_utc()
        if now_value.tzinfo is None:
            now_value = now_value.replace(tzinfo=timezone.utc)
        else:
            now_value = now_value.astimezone(timezone.utc)
        now_text = self._timestamp(now_value)
        token_hash = hashlib.sha256(str(session_token).encode("ascii")).hexdigest()
        failure = None
        result = None
        with self.database.transaction() as conn:
            row = conn.execute(
                "SELECT s.id AS session_id, s.user_id, s.expires_at, u.username, u.username_normalized, "
                "u.display_name, u.password_hash, u.status, u.must_change_password "
                "FROM user_sessions s JOIN users u ON u.id=s.user_id "
                "WHERE s.token_hash=? AND s.revoked_at IS NULL",
                (token_hash,),
            ).fetchone()
            if row is None or row["status"] != "active" or row["expires_at"] <= now_text:
                failure = "نشست معتبر نیست؛ دوباره وارد شوید."
            else:
                throttle = conn.execute(
                    "SELECT locked_until FROM login_throttles WHERE username_normalized=?",
                    (row["username_normalized"],),
                ).fetchone()
                if throttle and throttle["locked_until"] and throttle["locked_until"] > now_text:
                    failure = "نام کاربری یا رمز عبور صحیح نیست، یا حساب در دسترس نیست. کمی بعد دوباره تلاش کنید."
                elif not verify_password(password if isinstance(password, str) else "", row["password_hash"]):
                    self._register_login_failure(conn, row["username_normalized"], now_value, now_text)
                    self._record_login_attempt(conn, row["username_normalized"], row["user_id"],
                                               False, device_id, "invalid_unlock_password", now_text)
                    self._audit(conn, "session_unlock_failed", None, row["user_id"],
                                {"device_id": str(device_id or "")}, now_text)
                    failure = "رمز عبور صحیح نیست."
                else:
                    conn.execute(
                        "INSERT INTO login_throttles(username_normalized, window_started_at, failure_count, locked_until) "
                        "VALUES(?, ?, 0, NULL) ON CONFLICT(username_normalized) DO UPDATE SET "
                        "window_started_at=excluded.window_started_at, failure_count=0, locked_until=NULL",
                        (row["username_normalized"], now_text),
                    )
                    conn.execute("UPDATE user_sessions SET last_seen_at=? WHERE id=?",
                                 (now_text, row["session_id"]))
                    self._record_login_attempt(conn, row["username_normalized"], row["user_id"],
                                               True, device_id, "session_unlocked", now_text)
                    self._audit(conn, "session_unlocked", row["user_id"], row["user_id"],
                                {"device_id": str(device_id or "")}, now_text)
                    result = {
                        "session_id": row["session_id"], "user_id": row["user_id"],
                        "username": row["username"], "display_name": row["display_name"],
                        "must_change_password": bool(row["must_change_password"]),
                        "permissions": self._user_permission_codes(conn, row["user_id"]),
                        "is_system_owner": self._is_system_owner(conn, row["user_id"]),
                        "is_locked": False, "expires_at": row["expires_at"],
                    }
        if failure:
            raise AuthenticationError(failure)
        return result

    def change_password(self, user_id, current_password, new_password):
        now_text = self._timestamp()
        with self.database.transaction() as conn:
            user = conn.execute("SELECT username, password_hash FROM users WHERE id = ? AND status = 'active'", (user_id,)).fetchone()
            if user is None or not verify_password(current_password or "", user["password_hash"]):
                raise AuthenticationError("رمز عبور فعلی صحیح نیست.")
            value = validate_password(new_password, username=user["username"])
            encoded = hash_password(value, iterations=self.password_iterations)
            conn.execute("UPDATE users SET password_hash = ?, must_change_password = 0, updated_at = ? WHERE id = ?",
                         (encoded, now_text, user_id))
            conn.execute("UPDATE user_sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL", (now_text, user_id))
            self._audit(conn, "password_changed", user_id, user_id, {}, now_text)

    def admin_reset_password(self, actor_user_id, target_user_id, new_temporary_password):
        self._validate_actor_permission(actor_user_id, "users.reset_password")
        if actor_user_id == target_user_id:
            raise ValueError("برای تغییر رمز خودتان از فرایند تغییر رمز استفاده کنید.")
        now_text = self._timestamp()
        with self.database.transaction() as conn:
            self._require_permission(conn, actor_user_id, "users.reset_password")
            target = conn.execute("SELECT username, is_system_owner FROM users WHERE id = ?", (target_user_id,)).fetchone()
            if target is None:
                raise ValueError("کاربر موردنظر پیدا نشد.")
            if target["is_system_owner"]:
                raise AuthorizationError("بازنشانی مدیر اصلی فقط با کد بازیابی اختصاصی انجام می‌شود.")
            value = validate_password(new_temporary_password, username=target["username"])
            encoded = hash_password(value, iterations=self.password_iterations)
            conn.execute("UPDATE users SET password_hash = ?, must_change_password = 1, updated_at = ? WHERE id = ?",
                         (encoded, now_text, target_user_id))
            conn.execute("UPDATE user_sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL", (now_text, target_user_id))
            self._audit(conn, "password_admin_reset", actor_user_id, target_user_id,
                        {"must_change_password": True}, now_text)

    def recover_with_code(self, username, recovery_code, new_password):
        normalized = self.normalize_username(username)
        now = self.now_utc()
        now_text = self._timestamp(now)
        code_normalized = "".join(str(recovery_code or "").upper().split()).replace("-", "")
        if len(code_normalized) != 16 or any(char not in self.RECOVERY_CODE_ALPHABET for char in code_normalized):
            raise AuthenticationError("نام کاربری یا کد بازیابی صحیح نیست.")
        error = None
        result = None
        with self.database.transaction() as conn:
            throttle = conn.execute(
                "SELECT locked_until FROM login_throttles WHERE username_normalized = ?", (normalized,)
            ).fetchone()
            if throttle and throttle["locked_until"] and throttle["locked_until"] > now_text:
                error = "تلاش‌های بازیابی بیش از حد مجاز بوده است؛ کمی بعد دوباره تلاش کنید."
            else:
                user = conn.execute(
                    "SELECT id, username FROM users WHERE username_normalized = ? AND status = 'active'",
                    (normalized,),
                ).fetchone()
                matched = None
                if user is not None:
                    rows = conn.execute(
                        "SELECT id, code_salt, code_hash FROM recovery_codes WHERE user_id = ? AND used_at IS NULL",
                        (user["id"],),
                    ).fetchall()
                    for row in rows:
                        candidate = hash_recovery_code(code_normalized, row["code_salt"])
                        if hmac.compare_digest(candidate, row["code_hash"]):
                            matched = row
                            break
                if user is None or matched is None:
                    self._register_login_failure(conn, normalized, now, now_text)
                    self._record_login_attempt(conn, normalized, user["id"] if user else None,
                                               False, "recovery", "recovery_code_invalid", now_text)
                    self._audit(conn, "recovery_code_failed", None, user["id"] if user else None, {}, now_text)
                    error = "نام کاربری یا کد بازیابی صحیح نیست."
                else:
                    value = validate_password(new_password, username=user["username"])
                    encoded = hash_password(value, iterations=self.password_iterations)
                    conn.execute("UPDATE recovery_codes SET used_at = ? WHERE id = ?", (now_text, matched["id"]))
                    conn.execute("UPDATE users SET password_hash = ?, must_change_password = 0, updated_at = ? WHERE id = ?",
                                 (encoded, now_text, user["id"]))
                    conn.execute("UPDATE user_sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                                 (now_text, user["id"]))
                    conn.execute("UPDATE recovery_codes SET used_at = ? WHERE user_id = ? AND used_at IS NULL",
                                 (now_text, user["id"]))
                    conn.execute("INSERT INTO login_throttles(username_normalized, window_started_at, failure_count, locked_until) "
                                 "VALUES(?, ?, 0, NULL) ON CONFLICT(username_normalized) DO UPDATE SET "
                                 "window_started_at=excluded.window_started_at, failure_count=0, locked_until=NULL",
                                 (normalized, now_text))
                    new_codes = self._make_recovery_codes(user["id"], self.RECOVERY_CODE_COUNT)
                    self._store_recovery_codes(conn, user["id"], new_codes, now_text)
                    self._audit(conn, "password_recovered_with_code", user["id"], user["id"],
                                {"new_recovery_codes_issued": len(new_codes)}, now_text)
                    result = {"user_id": user["id"], "recovery_codes": new_codes}
        if error:
            raise AuthenticationError(error)
        return result

    def regenerate_recovery_codes(self, user_id, current_password):
        now_text = self._timestamp()
        with self.database.transaction() as conn:
            user = conn.execute("SELECT username, password_hash FROM users WHERE id = ? AND status = 'active'", (user_id,)).fetchone()
            if user is None or not verify_password(current_password or "", user["password_hash"]):
                raise AuthenticationError("برای صدور کدهای جدید، رمز عبور فعلی صحیح نیست.")
            conn.execute("UPDATE recovery_codes SET used_at = ? WHERE user_id = ? AND used_at IS NULL", (now_text, user_id))
            codes = self._make_recovery_codes(user_id, self.RECOVERY_CODE_COUNT)
            self._store_recovery_codes(conn, user_id, codes, now_text)
            self._audit(conn, "recovery_codes_regenerated", user_id, user_id,
                        {"recovery_codes_issued": len(codes)}, now_text)
        return codes

    def get_security_audit(self, actor_user_id, limit=100, offset=0):
        self._validate_actor_permission(actor_user_id, "audit.view")
        limit = max(1, min(int(limit), 1000))
        offset = max(0, int(offset))
        with self.database.read() as conn:
            self._require_permission(conn, actor_user_id, "audit.view")
            rows = conn.execute(
                "SELECT occurred_at, actor_user_id, subject_user_id, event_type, details_json "
                "FROM security_audit_log ORDER BY occurred_at DESC LIMIT ? OFFSET ?", (limit, offset),
            ).fetchall()
            result = []
            for row in rows:
                item = dict(row)
                item["details"] = json.loads(item.pop("details_json"))
                result.append(item)
            return result
