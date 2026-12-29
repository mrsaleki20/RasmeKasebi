"""Local ALMAS license issuance registry (issuer-side only).

This database is for the ALMAS-controlled offline issuer workstation. It stores
issuance records and signed customer tokens, never private signing keys.
"""
import json
import os
import re
import sqlite3
import uuid
from datetime import datetime, timezone


class LicenseRegistryError(Exception):
    pass


def utc_now_text():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _json_text(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _row_dict(row):
    return dict(row) if row is not None else None


class LicenseRegistry(object):
    """SQLite-backed customer, issuance and audit registry for ALMAS issuer."""

    SCHEMA_VERSION = 1

    def __init__(self, path):
        self.path = os.path.abspath(str(path))
        folder = os.path.dirname(self.path)
        if folder and not os.path.isdir(folder):
            os.makedirs(folder)
        self._initialize()

    @staticmethod
    def default_path():
        if os.name == "nt":
            base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or os.path.expanduser("~")
            return os.path.join(base, "ALMAS GROUP", "License Manager", "license_registry.sqlite3")
        base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
        return os.path.join(base, "almas-group", "license-manager", "license_registry.sqlite3")

    def backup_to(self, destination_path):
        """Create and verify a consistent SQLite backup of the issuer registry."""
        destination_path = os.path.abspath(str(destination_path))
        if os.path.normcase(destination_path) == os.path.normcase(self.path):
            raise LicenseRegistryError("مسیر نسخه پشتیبان نباید با دفتر اصلی یکسان باشد.")
        if os.path.exists(destination_path):
            raise LicenseRegistryError("فایل مقصد از قبل وجود دارد؛ برای جلوگیری از بازنویسی انتخاب نشد.")
        folder = os.path.dirname(destination_path)
        if folder and not os.path.isdir(folder):
            os.makedirs(folder)
        source = self._connect()
        target = None
        try:
            target = sqlite3.connect(destination_path)
            source.backup(target)
            result = target.execute("PRAGMA integrity_check").fetchone()
            if not result or result[0] != "ok":
                raise LicenseRegistryError("کنترل سلامت نسخه پشتیبان دفتر مجوزها ناموفق بود.")
            target.commit()
        except Exception:
            if target is not None:
                target.close()
                target = None
            try:
                os.remove(destination_path)
            except OSError:
                pass
            raise
        finally:
            source.close()
            if target is not None:
                target.close()
        try:
            os.chmod(destination_path, 0o600)
        except OSError:
            pass
        return destination_path

    def _connect(self):
        connection = sqlite3.connect(self.path, timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 15000")
        return connection

    def _initialize(self):
        connection = self._connect()
        try:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS registry_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS customers (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    organization_id TEXT NOT NULL UNIQUE,
                    customer_name TEXT NOT NULL,
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS activation_requests (
                    request_id TEXT PRIMARY KEY,
                    product_id TEXT NOT NULL,
                    device_id TEXT NOT NULL,
                    organization_id TEXT,
                    business_name TEXT NOT NULL DEFAULT '',
                    requested_at TEXT NOT NULL,
                    source_path TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'received',
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS license_issuances (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    license_id TEXT NOT NULL,
                    customer_id INTEGER NOT NULL REFERENCES customers(id),
                    product_id TEXT NOT NULL,
                    device_id TEXT NOT NULL,
                    license_type TEXT NOT NULL,
                    modules_json TEXT NOT NULL,
                    base_license_id TEXT,
                    issued_at TEXT NOT NULL,
                    expires_at TEXT,
                    payload_json TEXT NOT NULL,
                    token TEXT NOT NULL,
                    token_file_path TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'issued',
                    previous_issuance_id INTEGER REFERENCES license_issuances(id),
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_issuance_license ON license_issuances(license_id, id DESC);
                CREATE INDEX IF NOT EXISTS idx_issuance_customer ON license_issuances(customer_id, id DESC);
                CREATE INDEX IF NOT EXISTS idx_issuance_product_device ON license_issuances(product_id, device_id);
                CREATE TABLE IF NOT EXISTS audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_type TEXT NOT NULL,
                    entity_type TEXT NOT NULL,
                    entity_id TEXT NOT NULL,
                    details_json TEXT NOT NULL,
                    actor TEXT NOT NULL DEFAULT 'گروه تجاری الماس',
                    created_at TEXT NOT NULL
                );
                """
            )
            connection.execute(
                "INSERT OR REPLACE INTO registry_meta(key, value) VALUES('schema_version', ?)",
                (str(self.SCHEMA_VERSION),),
            )
            connection.commit()
        finally:
            connection.close()
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def _audit(self, connection, event_type, entity_type, entity_id, details, actor="گروه تجاری الماس"):
        connection.execute(
            "INSERT INTO audit_log(event_type, entity_type, entity_id, details_json, actor, created_at) "
            "VALUES(?, ?, ?, ?, ?, ?)",
            (event_type, entity_type, str(entity_id), _json_text(details), actor, utc_now_text()),
        )

    def get_customer(self, organization_id):
        connection = self._connect()
        try:
            return _row_dict(connection.execute(
                "SELECT * FROM customers WHERE organization_id=?", (str(organization_id),)
            ).fetchone())
        finally:
            connection.close()

    def upsert_customer(self, customer_name, organization_id, notes=None):
        customer_name = str(customer_name or "").strip()
        organization_id = str(organization_id or "").strip()
        if not customer_name:
            raise LicenseRegistryError("نام مشتری برای ثبت در دفتر مجوزها الزامی است.")
        if not organization_id:
            raise LicenseRegistryError("شناسه یکتای کسب‌وکار الزامی است.")
        now = utc_now_text()
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT id, customer_name FROM customers WHERE organization_id=?", (organization_id,)
            ).fetchone()
            if row:
                if notes is None:
                    connection.execute(
                        "UPDATE customers SET customer_name=?, updated_at=? WHERE id=?",
                        (customer_name, now, row["id"]),
                    )
                else:
                    connection.execute(
                        "UPDATE customers SET customer_name=?, notes=?, updated_at=? WHERE id=?",
                        (customer_name, str(notes or ""), now, row["id"]),
                    )
                customer_id = row["id"]
                event = "customer_updated"
            else:
                cursor = connection.execute(
                    "INSERT INTO customers(organization_id, customer_name, notes, created_at, updated_at) "
                    "VALUES(?, ?, ?, ?, ?)",
                    (organization_id, customer_name, str(notes or ""), now, now),
                )
                customer_id = cursor.lastrowid
                event = "customer_created"
            self._audit(connection, event, "customer", organization_id,
                        {"customer_name": customer_name})
            connection.commit()
            return customer_id
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def record_activation_request(self, request, source_path=""):
        request_id = str(request.get("request_id") or uuid.uuid4().hex)
        now = utc_now_text()
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "INSERT OR IGNORE INTO activation_requests(request_id, product_id, device_id, organization_id, "
                "business_name, requested_at, source_path, status, created_at) VALUES(?, ?, ?, ?, ?, ?, ?, 'received', ?)",
                (request_id, request["product_id"], request["device_id"], request.get("organization_id"),
                 request.get("business_name", ""), request["requested_at"], str(source_path or ""), now),
            )
            self._audit(connection, "activation_request_received", "activation_request", request_id,
                        {"product_id": request["product_id"], "device_id": request["device_id"],
                         "organization_id": request.get("organization_id")})
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
        return request_id

    def get_latest_license(self, license_id, product_id=None):
        connection = self._connect()
        try:
            if product_id:
                row = connection.execute(
                    "SELECT l.*, c.customer_name, c.organization_id FROM license_issuances l "
                    "JOIN customers c ON c.id=l.customer_id WHERE l.license_id=? AND l.product_id=? "
                    "ORDER BY l.id DESC LIMIT 1", (str(license_id), str(product_id))
                ).fetchone()
            else:
                row = connection.execute(
                    "SELECT l.*, c.customer_name, c.organization_id FROM license_issuances l "
                    "JOIN customers c ON c.id=l.customer_id WHERE l.license_id=? ORDER BY l.id DESC LIMIT 1",
                    (str(license_id),)
                ).fetchone()
            result = _row_dict(row)
            if result:
                result["modules"] = json.loads(result["modules_json"])
                result["payload"] = json.loads(result["payload_json"])
            return result
        finally:
            connection.close()

    def record_issued_license(self, customer_name, organization_id, token, payload, token_file_path="", event_type="license_issued"):
        customer_id = self.upsert_customer(customer_name, organization_id)
        now = utc_now_text()
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            previous = connection.execute(
                "SELECT * FROM license_issuances WHERE license_id=? AND product_id=? ORDER BY id DESC LIMIT 1",
                (payload["license_id"], payload["product_id"]),
            ).fetchone()
            if previous:
                same_identity = (
                    previous["device_id"] == payload["device_id"]
                    and previous["customer_id"] == customer_id
                    and previous["license_type"] == payload["license_type"]
                )
                if not same_identity:
                    raise LicenseRegistryError("شناسه مجوز قبلاً برای هویت یا نوع دیگری ثبت شده است.")
                if payload["license_type"] == "addon":
                    raise LicenseRegistryError("شناسه مجوز افزایشی نباید برای صدور مجدد استفاده شود.")
                connection.execute(
                    "UPDATE license_issuances SET status='renewed' WHERE id=?", (previous["id"],)
                )
            cursor = connection.execute(
                "INSERT INTO license_issuances(license_id, customer_id, product_id, device_id, license_type, "
                "modules_json, base_license_id, issued_at, expires_at, payload_json, token, token_file_path, "
                "status, previous_issuance_id, created_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'issued', ?, ?)",
                (payload["license_id"], customer_id, payload["product_id"], payload["device_id"],
                 payload["license_type"], _json_text(payload["modules"]), payload.get("base_license_id"),
                 payload["issued_at"], payload.get("expires_at"), _json_text(payload), token,
                 str(token_file_path or ""), previous["id"] if previous else None, now),
            )
            self._audit(connection, str(event_type), "license", payload["license_id"],
                        {"issuance_id": cursor.lastrowid, "product_id": payload["product_id"],
                         "device_id": payload["device_id"], "license_type": payload["license_type"],
                         "modules": payload["modules"], "expires_at": payload.get("expires_at")})
            connection.commit()
            return cursor.lastrowid
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def record_transfer_review(self, license_id, product_id, old_device_id, new_device_id, decision, notes=""):
        """Audit a manual transfer review; it does not remotely revoke offline tokens."""
        if decision not in ("pending", "approved_manual", "rejected"):
            raise LicenseRegistryError("وضعیت بررسی انتقال مجوز معتبر نیست.")
        if not re.match(r"^[0-9a-f]{64}$", str(old_device_id)) or not re.match(r"^[0-9a-f]{64}$", str(new_device_id)):
            raise LicenseRegistryError("شناسه دستگاه در درخواست انتقال معتبر نیست.")
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            latest = connection.execute(
                "SELECT id FROM license_issuances WHERE license_id=? AND product_id=? AND device_id=? "
                "ORDER BY id DESC LIMIT 1",
                (str(license_id), str(product_id), str(old_device_id)),
            ).fetchone()
            if latest is None:
                raise LicenseRegistryError("مجوز مبنا با شناسه دستگاه قبلی در دفتر ثبت یافت نشد.")
            if decision == "approved_manual":
                connection.execute(
                    "UPDATE license_issuances SET status='transfer_reviewed_manual' WHERE id=?",
                    (latest["id"],),
                )
            self._audit(connection, "license_transfer_" + decision, "license", license_id,
                        {"product_id": product_id, "old_device_id": old_device_id,
                         "new_device_id": new_device_id, "notes": str(notes or ""),
                         "remote_revocation": False})
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def list_activation_requests(self, limit=500):
        limit = max(1, min(int(limit), 2000))
        connection = self._connect()
        try:
            rows = connection.execute(
                "SELECT * FROM activation_requests ORDER BY requested_at DESC, rowid DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            connection.close()

    def list_active_addon_modules(self, base_license_id, product_id):
        """Return modules granted by unexpired add-ons linked to a base license."""
        base_license_id = str(base_license_id or "").strip()
        product_id = str(product_id or "").strip()
        if not base_license_id or not product_id:
            return set()
        now = utc_now_text()
        connection = self._connect()
        try:
            rows = connection.execute(
                "SELECT modules_json FROM license_issuances "
                "WHERE base_license_id=? AND product_id=? AND license_type='addon' "
                "AND status IN ('issued', 'renewed') "
                "AND (expires_at IS NULL OR expires_at > ?)",
                (base_license_id, product_id, now),
            ).fetchall()
            modules = set()
            for row in rows:
                try:
                    modules.update(json.loads(row["modules_json"]) or [])
                except (TypeError, ValueError):
                    # Do not silently unlock a module if a registry row is malformed.
                    raise LicenseRegistryError("سوابق یکی از افزونه‌های ثبت‌شده قابل خواندن نیست؛ صدور افزونه جدید متوقف شد.")
            return modules
        finally:
            connection.close()

    def list_customers(self, limit=500):
        limit = max(1, min(int(limit), 2000))
        connection = self._connect()
        try:
            rows = connection.execute(
                "SELECT c.*, COUNT(l.id) AS license_count FROM customers c "
                "LEFT JOIN license_issuances l ON l.customer_id=c.id "
                "GROUP BY c.id ORDER BY c.updated_at DESC, c.id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            connection.close()

    def list_recent_licenses(self, limit=100):
        limit = max(1, min(int(limit), 500))
        connection = self._connect()
        try:
            rows = connection.execute(
                "SELECT l.*, c.customer_name, c.organization_id FROM license_issuances l "
                "JOIN customers c ON c.id=l.customer_id ORDER BY l.id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            connection.close()

    def list_audit_events(self, limit=200):
        limit = max(1, min(int(limit), 1000))
        connection = self._connect()
        try:
            rows = connection.execute(
                "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            result = []
            for row in rows:
                item = dict(row)
                item["details"] = json.loads(item.pop("details_json"))
                result.append(item)
            return result
        finally:
            connection.close()
