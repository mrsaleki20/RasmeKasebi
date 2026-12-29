"""SQLite persistence for users, roles, permissions and security events.

This layer uses the Python standard library only so the Windows 7 / Python 3.8
build does not require a database driver package for authentication data.
"""
import os
import sqlite3
import threading
from contextlib import contextmanager

from .permissions import PERMISSIONS, ROLE_DEFINITIONS

SCHEMA_VERSION = 7

_SCHEMA = [
    """CREATE TABLE IF NOT EXISTS schema_migrations (
        version INTEGER PRIMARY KEY,
        applied_at TEXT NOT NULL,
        description TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS users (
        id TEXT PRIMARY KEY,
        username TEXT NOT NULL,
        username_normalized TEXT NOT NULL UNIQUE,
        display_name TEXT NOT NULL,
        password_hash TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'disabled')),
        is_system_owner INTEGER NOT NULL DEFAULT 0 CHECK (is_system_owner IN (0, 1)),
        must_change_password INTEGER NOT NULL DEFAULT 0 CHECK (must_change_password IN (0, 1)),
        email TEXT NOT NULL DEFAULT '',
        email_verified_at TEXT,
        phone TEXT NOT NULL DEFAULT '',
        phone_verified_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        last_login_at TEXT,
        created_by_user_id TEXT,
        FOREIGN KEY (created_by_user_id) REFERENCES users(id) ON DELETE SET NULL
    )""",
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_users_single_system_owner ON users(is_system_owner) WHERE is_system_owner = 1",
    "CREATE INDEX IF NOT EXISTS ix_users_status ON users(status)",
    """CREATE TRIGGER IF NOT EXISTS trg_users_no_hard_delete
        BEFORE DELETE ON users BEGIN
            SELECT RAISE(ABORT, 'user accounts must be disabled, not deleted');
        END""",
    """CREATE TABLE IF NOT EXISTS roles (
        id TEXT PRIMARY KEY,
        code TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        is_builtin INTEGER NOT NULL DEFAULT 0 CHECK (is_builtin IN (0, 1)),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS permissions (
        code TEXT PRIMARY KEY,
        module_code TEXT NOT NULL,
        action_code TEXT NOT NULL,
        title_fa TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS role_permissions (
        role_id TEXT NOT NULL,
        permission_code TEXT NOT NULL,
        allowed INTEGER NOT NULL DEFAULT 1 CHECK (allowed IN (0, 1)),
        created_at TEXT NOT NULL,
        PRIMARY KEY (role_id, permission_code),
        FOREIGN KEY (role_id) REFERENCES roles(id) ON DELETE CASCADE,
        FOREIGN KEY (permission_code) REFERENCES permissions(code) ON DELETE RESTRICT
    )""",
    """CREATE TABLE IF NOT EXISTS user_roles (
        user_id TEXT NOT NULL,
        role_id TEXT NOT NULL,
        assigned_at TEXT NOT NULL,
        assigned_by_user_id TEXT,
        PRIMARY KEY (user_id, role_id),
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
        FOREIGN KEY (role_id) REFERENCES roles(id) ON DELETE RESTRICT,
        FOREIGN KEY (assigned_by_user_id) REFERENCES users(id) ON DELETE SET NULL
    )""",
    """CREATE TABLE IF NOT EXISTS user_permission_overrides (
        user_id TEXT NOT NULL,
        permission_code TEXT NOT NULL,
        effect TEXT NOT NULL CHECK (effect IN ('allow', 'deny')),
        updated_at TEXT NOT NULL,
        updated_by_user_id TEXT,
        PRIMARY KEY (user_id, permission_code),
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
        FOREIGN KEY (permission_code) REFERENCES permissions(code) ON DELETE RESTRICT,
        FOREIGN KEY (updated_by_user_id) REFERENCES users(id) ON DELETE SET NULL
    )""",
    """CREATE TABLE IF NOT EXISTS recovery_codes (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        code_salt BLOB NOT NULL,
        code_hash TEXT NOT NULL,
        created_at TEXT NOT NULL,
        used_at TEXT,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
    )""",
    "CREATE INDEX IF NOT EXISTS ix_recovery_codes_user_unused ON recovery_codes(user_id, used_at)",
    """CREATE TABLE IF NOT EXISTS password_reset_tokens (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        channel TEXT NOT NULL CHECK (channel IN ('email', 'sms', 'admin', 'recovery_code')),
        token_hash TEXT NOT NULL UNIQUE,
        issued_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        consumed_at TEXT,
        issued_by_user_id TEXT,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
        FOREIGN KEY (issued_by_user_id) REFERENCES users(id) ON DELETE SET NULL
    )""",
    """CREATE TABLE IF NOT EXISTS user_sessions (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        token_hash TEXT NOT NULL UNIQUE,
        device_id TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        last_seen_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        revoked_at TEXT,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
    )""",
    "CREATE INDEX IF NOT EXISTS ix_user_sessions_active ON user_sessions(user_id, revoked_at, expires_at)",
    """CREATE TABLE IF NOT EXISTS login_attempts (
        id TEXT PRIMARY KEY,
        user_id TEXT,
        username_normalized TEXT NOT NULL,
        attempted_at TEXT NOT NULL,
        succeeded INTEGER NOT NULL CHECK (succeeded IN (0, 1)),
        device_id TEXT NOT NULL DEFAULT '',
        failure_code TEXT NOT NULL DEFAULT '',
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL
    )""",
    "CREATE INDEX IF NOT EXISTS ix_login_attempts_username_time ON login_attempts(username_normalized, attempted_at)",
    """CREATE TABLE IF NOT EXISTS login_throttles (
        username_normalized TEXT PRIMARY KEY,
        window_started_at TEXT NOT NULL,
        failure_count INTEGER NOT NULL DEFAULT 0,
        locked_until TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS security_audit_log (
        id TEXT PRIMARY KEY,
        occurred_at TEXT NOT NULL,
        actor_user_id TEXT,
        subject_user_id TEXT,
        event_type TEXT NOT NULL,
        details_json TEXT NOT NULL DEFAULT '{}',
        FOREIGN KEY (actor_user_id) REFERENCES users(id) ON DELETE SET NULL,
        FOREIGN KEY (subject_user_id) REFERENCES users(id) ON DELETE SET NULL
    )""",
    """CREATE TABLE IF NOT EXISTS security_settings (
        setting_key TEXT PRIMARY KEY,
        setting_value TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        updated_by_user_id TEXT,
        FOREIGN KEY (updated_by_user_id) REFERENCES users(id) ON DELETE SET NULL
    )""",
    """CREATE TABLE IF NOT EXISTS user_session_preferences (
        user_id TEXT PRIMARY KEY,
        idle_lock_enabled INTEGER NOT NULL DEFAULT 1 CHECK (idle_lock_enabled IN (0, 1)),
        idle_timeout_minutes INTEGER NOT NULL DEFAULT 30 CHECK (idle_timeout_minutes BETWEEN 1 AND 120),
        updated_at TEXT NOT NULL,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
    )""",
    """CREATE TABLE IF NOT EXISTS user_biometric_bindings (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        windows_sid TEXT NOT NULL,
        device_fingerprint TEXT NOT NULL,
        fingerprint_enabled INTEGER NOT NULL DEFAULT 0 CHECK (fingerprint_enabled IN (0, 1)),
        hello_credential_id BLOB,
        hello_public_key BLOB,
        hello_sign_count INTEGER NOT NULL DEFAULT 0 CHECK (hello_sign_count >= 0),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        last_used_at TEXT,
        revoked_at TEXT,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
        UNIQUE (user_id, windows_sid, device_fingerprint)
    )""",
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_biometric_active_windows_identity "
    "ON user_biometric_bindings(windows_sid, device_fingerprint) WHERE revoked_at IS NULL",
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_biometric_hello_credential "
    "ON user_biometric_bindings(hello_credential_id) WHERE hello_credential_id IS NOT NULL AND revoked_at IS NULL",
    "CREATE INDEX IF NOT EXISTS ix_biometric_user_active "
    "ON user_biometric_bindings(user_id, revoked_at)",
    "CREATE INDEX IF NOT EXISTS ix_security_audit_occurred_at ON security_audit_log(occurred_at)",
    "CREATE INDEX IF NOT EXISTS ix_security_audit_subject ON security_audit_log(subject_user_id, occurred_at)",
    """CREATE TRIGGER IF NOT EXISTS trg_security_audit_no_update
        BEFORE UPDATE ON security_audit_log BEGIN
            SELECT RAISE(ABORT, 'security audit records are immutable');
        END""",
    """CREATE TRIGGER IF NOT EXISTS trg_security_audit_no_delete
        BEFORE DELETE ON security_audit_log BEGIN
            SELECT RAISE(ABORT, 'security audit records are immutable');
        END""",
]


class IdentityDatabase(object):
    """Thread-serialized SQLite connection for the identity subsystem.

    For future multiple-PC deployments, clients must call a central service;
    they must never open a shared SQLite file directly over a network share.
    """

    def __init__(self, path):
        self.path = str(path)
        if self.path != ":memory:":
            parent = os.path.dirname(os.path.abspath(self.path))
            if parent and not os.path.isdir(parent):
                os.makedirs(parent)
        self._lock = threading.RLock()
        self._connection = sqlite3.connect(
            self.path, timeout=15, isolation_level=None, check_same_thread=False
        )
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA foreign_keys = ON")
        self._connection.execute("PRAGMA busy_timeout = 15000")
        if self.path != ":memory:":
            self._connection.execute("PRAGMA journal_mode = WAL")
        self._connection.execute("PRAGMA synchronous = FULL")

    @contextmanager
    def transaction(self):
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                yield self._connection
                self._connection.commit()
            except Exception:
                self._connection.rollback()
                raise

    @contextmanager
    def read(self):
        with self._lock:
            yield self._connection

    def initialize(self, now_text):
        with self.transaction() as conn:
            current = conn.execute("PRAGMA user_version").fetchone()[0]
            if current > SCHEMA_VERSION:
                raise RuntimeError("نسخه دیتابیس از نسخه این برنامه جدیدتر است.")
            for statement in _SCHEMA:
                conn.execute(statement)
            if current < 1:
                self._seed_catalog(conn, now_text)
                conn.execute(
                    "INSERT INTO schema_migrations(version, applied_at, description) VALUES(?, ?, ?)",
                    (1, now_text, "ایجاد هسته کاربران، نقش‌ها، مجوزها و رویدادهای امنیتی"),
                )
                current = 1
                conn.execute("PRAGMA user_version = 1")
            if current < 2:
                conn.execute(
                    "INSERT OR IGNORE INTO security_settings(setting_key, setting_value, updated_at, updated_by_user_id) "
                    "VALUES('idle_lock_enabled', '1', ?, NULL)",
                    (now_text,),
                )
                conn.execute(
                    "INSERT OR IGNORE INTO security_settings(setting_key, setting_value, updated_at, updated_by_user_id) "
                    "VALUES('idle_timeout_minutes', '30', ?, NULL)",
                    (now_text,),
                )
                conn.execute(
                    "INSERT OR IGNORE INTO schema_migrations(version, applied_at, description) VALUES(?, ?, ?)",
                    (2, now_text, "افزودن تنظیمات قفل خودکار نشست و بازه عدم فعالیت"),
                )
                conn.execute("PRAGMA user_version = 2")
            if current < 3:
                # Add the party deactivation permission without resetting existing
                # users, role assignments or their custom permission choices.
                permission = PERMISSIONS["parties.disable"]
                conn.execute(
                    "INSERT OR IGNORE INTO permissions(code,module_code,action_code,title_fa) VALUES(?,?,?,?)",
                    ("parties.disable", permission[0], permission[1], permission[2]),
                )
                for role_code in ("owner", "manager"):
                    role = conn.execute("SELECT id FROM roles WHERE code=?", (role_code,)).fetchone()
                    if role:
                        conn.execute(
                            "INSERT OR IGNORE INTO role_permissions(role_id,permission_code,allowed,created_at) "
                            "VALUES(?,?,1,?)",
                            (role["id"], "parties.disable", now_text),
                        )
                conn.execute(
                    "INSERT OR IGNORE INTO schema_migrations(version, applied_at, description) VALUES(?, ?, ?)",
                    (3, now_text, "افزودن مجوز مدیریت وضعیت اشخاص و طرف‌حساب‌ها"),
                )
                conn.execute("PRAGMA user_version = 3")
                current = 3
            if current < 4:
                # The built-in observer role must remain read-only for the party
                # register. Custom roles and user-specific overrides are untouched.
                viewer = conn.execute("SELECT id FROM roles WHERE code='viewer'").fetchone()
                if viewer:
                    conn.execute(
                        "DELETE FROM role_permissions WHERE role_id=? AND permission_code IN (?,?)",
                        (viewer["id"], "parties.create", "parties.edit"),
                    )
                conn.execute(
                    "INSERT OR IGNORE INTO schema_migrations(version, applied_at, description) VALUES(?, ?, ?)",
                    (4, now_text, "محدودسازی نقش مشاهده‌گر به مشاهدهٔ اشخاص بدون امکان ثبت و ویرایش"),
                )
                conn.execute("PRAGMA user_version = 4")
            if current < 5:
                # Add the two new Stage 10 safeguards to already-installed
                # databases. Only the built-in owner and manager roles receive
                # these powers; custom roles and individual overrides stay intact.
                new_permissions = (
                    "sales.override_below_contract_price",
                    "consignments.contracts.manage",
                )
                for code in new_permissions:
                    details = PERMISSIONS[code]
                    conn.execute(
                        "INSERT OR IGNORE INTO permissions(code,module_code,action_code,title_fa) VALUES(?,?,?,?)",
                        (code, details[0], details[1], details[2]),
                    )
                    for role_code in ("owner", "manager"):
                        role = conn.execute("SELECT id FROM roles WHERE code=?", (role_code,)).fetchone()
                        if role:
                            conn.execute(
                                "INSERT OR IGNORE INTO role_permissions(role_id,permission_code,allowed,created_at) VALUES(?,?,1,?)",
                                (role["id"], code, now_text),
                            )
                conn.execute(
                    "INSERT OR IGNORE INTO schema_migrations(version, applied_at, description) VALUES(?, ?, ?)",
                    (5, now_text, "افزودن مجوزهای امن حق‌العمل و فروش زیر قیمت تضمینی برای مدیران"),
                )
                conn.execute("PRAGMA user_version = 5")
                current = 5
            if current < 6:
                # Preserve the former global idle policy as each existing user's
                # initial preference. Each account can then change its own value.
                enabled_row = conn.execute(
                    "SELECT setting_value FROM security_settings WHERE setting_key='idle_lock_enabled'"
                ).fetchone()
                timeout_row = conn.execute(
                    "SELECT setting_value FROM security_settings WHERE setting_key='idle_timeout_minutes'"
                ).fetchone()
                enabled_value = 1 if enabled_row is None or str(enabled_row[0]) == "1" else 0
                try:
                    timeout_value = int(timeout_row[0]) if timeout_row is not None else 30
                except (TypeError, ValueError):
                    timeout_value = 30
                timeout_value = min(120, max(1, timeout_value))
                conn.execute(
                    "INSERT OR IGNORE INTO user_session_preferences "
                    "(user_id, idle_lock_enabled, idle_timeout_minutes, updated_at) "
                    "SELECT id, ?, ?, ? FROM users",
                    (enabled_value, timeout_value, now_text),
                )
                conn.execute(
                    "INSERT OR IGNORE INTO schema_migrations(version, applied_at, description) VALUES(?, ?, ?)",
                    (6, now_text, "افزودن تنظیمات شخصی قفل نشست برای هر کاربر با بازه ۱ تا ۱۲۰ دقیقه"),
                )
                conn.execute("PRAGMA user_version = 6")
                current = 6
            if current < 7:
                # Add one-to-one binding between a Windows SID/device and one
                # Rasme Kasebi account. Only public WebAuthn credential data is
                # stored; no biometric image/template/private key is persisted.
                conn.execute(
                    "INSERT OR IGNORE INTO schema_migrations(version, applied_at, description) VALUES(?, ?, ?)",
                    (7, now_text, "افزودن پیوند امن اثر انگشت و Windows Hello به حساب ویندوز و دستگاه"),
                )
                conn.execute("PRAGMA user_version = 7")

            # Idempotently synchronize permission definitions for databases created by
            # older releases. Per-user permission overrides reference permissions(code),
            # so a code known to the current UI must exist before an override is saved.
            # This only inserts catalogue metadata; it never grants permissions to roles.
            for code, details in PERMISSIONS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO permissions(code,module_code,action_code,title_fa) VALUES(?,?,?,?)",
                    (code, details[0], details[1], details[2]),
                )

    @staticmethod
    def _seed_catalog(conn, now_text):
        for code, details in PERMISSIONS.items():
            module_code, action_code, title_fa = details
            conn.execute(
                "INSERT INTO permissions(code, module_code, action_code, title_fa) VALUES(?, ?, ?, ?)",
                (code, module_code, action_code, title_fa),
            )
        for code, definition in ROLE_DEFINITIONS.items():
            role_id = "role-" + code
            conn.execute(
                "INSERT INTO roles(id, code, name, description, is_builtin, created_at, updated_at) "
                "VALUES(?, ?, ?, ?, 1, ?, ?)",
                (role_id, code, definition["name"], definition["description"], now_text, now_text),
            )
            for permission_code in definition["permissions"]:
                conn.execute(
                    "INSERT INTO role_permissions(role_id, permission_code, allowed, created_at) "
                    "VALUES(?, ?, 1, ?)",
                    (role_id, permission_code, now_text),
                )

    def close(self):
        with self._lock:
            self._connection.close()
